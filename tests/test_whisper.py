"""Subtitles made from a file's sound on this computer (core/whisper.py,
ui/mw_whisper.py): the sound the app's player reads, whisper-cli's command, the
person's own files alone, the speech model's download (https to Hugging
Face alone, its size and SHA-256, never offline) and its check before every
use, the subtitle never written over a file, nothing while viewing
privately, and the build from pinned source."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import offline, own_convert, privacy, whisper
from tests import workflows
from tests.own_player import Job, needs_player, no_program

ROOT = Path(__file__).resolve().parent.parent
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="the fake programs are shell scripts")


def _model(data: bytes, key: str = "test") -> whisper.Model:
    return whisper.Model(key, f"ggml-{key}.bin", len(data), hashlib.sha256(data).hexdigest(),
                         "whisper_model_base")


#: Big enough for a model (well_formed asks a megabyte), small for a test.
BYTES = bytes(range(256)) * 4100


# -- the commands --------------------------------------------------------------------

def test_whisper_cli_gets_an_argument_list_with_every_path_after_its_option():
    cmd = whisper.whisper_args("/opt/w/whisper-cli", "-model.bin", "-sound.wav", "-out",
                               language="sv", translate=True, threads=3)
    assert all(isinstance(a, str) for a in cmd) and cmd[0] == "/opt/w/whisper-cli"
    for option, value in (("--model", "-model.bin"), ("--file", "-sound.wav"),
                          ("--output-file", "-out"), ("--language", "sv"), ("--threads", "3")):
        assert cmd[cmd.index(option) + 1] == value
    # A path is only ever the value of its option, never a word on its own.
    paths = {"-model.bin", "-sound.wav", "-out"}
    for i, word in enumerate(cmd):
        if word in paths:
            assert cmd[i - 1] in ("--model", "--file", "--output-file")
    assert "--translate" in cmd and "--output-srt" in cmd and "--print-progress" in cmd
    # Every log line kept: the language it found is one of them.
    assert "--no-prints" not in cmd and "-np" not in cmd
    plain = whisper.whisper_args("w", "m", "s", "o")
    assert "--translate" not in plain and plain[plain.index("--language") + 1] == "auto"
    for bad in ("sv --translate", "-x", "", "svenska", "../x"):
        with pytest.raises(whisper.WhisperError):
            whisper.whisper_args("w", "m", "s", "o", language=bad)


@needs_player
@POSIX
def test_the_player_reads_the_first_sound_as_whisper_reads_it(tmp_path, monkeypatch):
    import wave
    started = no_program(monkeypatch)
    film = tmp_path / "-Film.wmv.mp4"            # a name that could be an option
    made = shutil.which("ffmpeg")
    if made is None:
        pytest.skip("ffmpeg makes the test's film")
    subprocess.run([made, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=128x72:d=3", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=3", "-c:v", "mpeg4", "-c:a", "aac",
                    "-ac", "2", str(film)], check=True)
    started.clear()
    wav = tmp_path / "sound.wav"
    os.close(os.open(wav, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    run = whisper.Run(video=str(film), program="w", model=_model(BYTES), work_base="w", fallback=None)
    run._extract(str(wav))
    assert not started and stat.S_IMODE(os.stat(wav).st_mode) == 0o600
    with wave.open(str(wav)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 16000, 2)
        assert abs(w.getnframes() / 16000 - 3) < 0.15
        assert max(w.readframes(16000)) > 0
    # A film without a sound says so; what is no film at all is not read.
    silent = tmp_path / "silent.mp4"
    subprocess.run([made, "-v", "error", "-i", str(film), "-an", "-c", "copy", str(silent)], check=True)
    for path, code in ((silent, "no_sound"), (tmp_path / "x.mkv", "extract")):
        run.video = str(path)
        with pytest.raises(whisper.WhisperError) as e:
            run._extract(str(wav))
        assert e.value.code == code


def test_a_cancelled_run_stops_the_reading_of_the_sound(tmp_path, monkeypatch):
    jobs = []

    class Reading(Job):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            jobs.append(self)
            threading.Timer(0.2, run.cancel).start()

        def close(self):
            self.kill()
    monkeypatch.setattr(own_convert, "look", lambda path: None)
    monkeypatch.setattr(own_convert, "Conversion", Reading)
    run = whisper.Run(video="/m/film.mkv", program="w", model=_model(BYTES), work_base="w", fallback=None)
    began = time.monotonic()
    with pytest.raises(whisper.WhisperError) as e:
        run._extract(str(tmp_path / "sound.wav"))
    assert e.value.code == "cancelled" and time.monotonic() - began < 5
    assert [(j.source, j.form, j.code) for j in jobs] == [("/m/film.mkv", "wav", 1)]


def test_half_the_cores():
    assert whisper.threads_for(8) == 4 and whisper.threads_for(1) == 1
    assert whisper.threads_for(None) >= 1 and whisper.threads_for(256) == 32


def test_the_program_is_the_bundles_own_first(tmp_path, monkeypatch):
    exe = tmp_path / "whisper-cli"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert whisper.program(frozen=True, which=lambda _n: "/usr/bin/whisper-cli",
                           environ={}) == str(exe)
    assert whisper.program(frozen=False, which=lambda _n: "/usr/bin/whisper-cli",
                           environ={}) == "/usr/bin/whisper-cli"
    # A name in the environment: an absolute path alone, after the PATH.
    assert whisper.program(frozen=False, which=lambda _n: None,
                           environ={whisper.ENV: str(exe)}) == str(exe)
    assert whisper.program(frozen=False, which=lambda _n: None,
                           environ={whisper.ENV: "whisper-cli"}) is None


def test_the_version_it_says():
    assert whisper.parse_version(b"whisper.cpp version: 1.9.6\n") == "1.9.6"
    assert whisper.parse_version("whisper.cpp version: 1.9.6-dev") == "1.9.6"
    assert whisper.parse_version(b"nothing") == ""


def test_what_the_program_says_is_read_for_its_numbers_alone():
    assert whisper.parse_progress("whisper_print_progress_callback: progress =  45%") == 45
    assert whisper.parse_progress("progress = 100%") == 100
    assert whisper.parse_progress("progress = 999%") is None
    assert whisper.parse_language(
        "whisper_full_with_state: auto-detected language: sv (p = 0.981)") == "sv"
    assert whisper.parse_language("language: sv") is None
    assert whisper.parse_segment_end("[00:01:02.000 --> 00:01:05.500]  Hej") == 65.5
    assert whisper.parse_segment_end("[00:61:02.000 --> 00:61:05.500]  x") is None
    assert whisper.parse_segment_end("text [00:00:01.000 --> 00:00:02.000]") is None


# -- only the person's own files -----------------------------------------------------

def test_only_a_file_of_this_computer(tmp_path):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    assert whisper.is_local_file(str(film)) and whisper.looks_local(str(film))
    for other in ("http://host/film.mkv", "https://h/f.mkv", "file:///home/f.mkv", "smb://nas/f.mkv",
                  "//nas/share/f.mkv", "\\\\nas\\share\\f.mkv", "relative/f.mkv", "", None,
                  "rtsp://cam/1", "ytdl://x", "/a\x00b", "/a\nb"):
        assert not whisper.looks_local(other), other
        assert not whisper.is_local_file(other), other
    assert not whisper.is_local_file(str(tmp_path))                 # a folder
    assert not whisper.is_local_file(str(tmp_path / "gone.mkv"))


def test_a_run_refuses_anything_but_a_local_file(tmp_path):
    run = whisper.Run(video="http://host/film.mkv", program="w", model=_model(BYTES),
                      work_base=str(tmp_path / "work"), fallback=None, models_base=tmp_path)
    with pytest.raises(whisper.WhisperError) as e:
        run.start()
    assert e.value.code == "not_local"


# -- the models ----------------------------------------------------------------------

def test_the_models_offered():
    table = whisper.models()
    assert [m.key for m in table] == ["base", "small", "large-v3-turbo"]
    assert whisper.model_by_key(whisper.DEFAULT_MODEL) is not None
    for m in table:
        assert whisper.well_formed(m) and re.fullmatch(r"[0-9a-f]{64}", m.sha256)
        assert ".en" not in m.file                               # multilingual: it can translate
    # Hugging Face's own record of each file (its LFS pointer).
    assert whisper.model_by_key("small").size == 487601967
    assert whisper.model_by_key("small").sha256.startswith("1be3a9b2063867b9")
    # An English-only model or one without a checksum is never offered.
    assert not whisper.well_formed(whisper.Model("x", "ggml-base.en.bin", 1 << 21, "0" * 64, "w"))
    assert not whisper.well_formed(whisper.Model("x", "ggml-x.bin", 1 << 21, "", "w"))
    assert not whisper.well_formed(whisper.Model("x", "../ggml-x.bin", 1 << 21, "0" * 64, "w"))


def test_a_model_is_hashed_before_every_use_and_a_changed_one_is_not_used(tmp_path):
    model = _model(BYTES)
    path = tmp_path / model.file
    path.write_bytes(BYTES)
    assert whisper.model_ok(model, tmp_path)
    assert [m.key for m, _s in whisper.on_disk(tmp_path, (model,))] == ["test"]
    changed = bytearray(BYTES)
    changed[1000] ^= 1
    path.write_bytes(bytes(changed))
    assert not whisper.model_ok(model, tmp_path)
    assert not path.exists()                                    # not used, and gone
    assert not whisper.model_ok(model, tmp_path)


@POSIX
def test_a_link_in_a_models_place_is_never_read(tmp_path):
    model = _model(BYTES)
    real = tmp_path / "elsewhere.bin"
    real.write_bytes(BYTES)
    (tmp_path / model.file).symlink_to(real)
    assert not whisper.model_ok(model, tmp_path)
    assert real.read_bytes() == BYTES                            # what it pointed at untouched


class _Answer:
    def __init__(self, status=200, body=b"", headers=None, location=None):
        self.status_code = status
        self.body = body
        self.headers = dict(headers or {})
        if location is not None:
            self.headers["Location"] = location
        self.is_redirect = location is not None

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _getter(answers):
    asked: list = []

    def get(url, **kw):
        asked.append((url, kw))
        assert kw.get("allow_redirects") is False                 # followed by hand
        assert set(kw["headers"]) == {"User-Agent"}
        return answers[len(asked) - 1]
    return get, asked


def test_a_model_is_put_in_place_only_with_its_size_and_checksum(tmp_path):
    model = _model(BYTES)
    get, asked = _getter([_Answer(302, location="https://us.aws.cdn.hf.co/x/y?sig=1"),
                          _Answer(200, BYTES, {"Content-Length": str(len(BYTES))})])
    seen = []
    path = whisper.download_model(model, tmp_path, get=get, progress=lambda a, b: seen.append(a))
    assert path == tmp_path / model.file and path.read_bytes() == BYTES
    assert asked[0][0] == whisper.BASE_URL + model.file and asked[1][0].startswith("https://us.aws.cdn.hf.co/")
    assert seen[-1] == len(BYTES) and not (tmp_path / (model.file + ".part")).exists()
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize("answer, why", [
    (_Answer(200, BYTES[:-1] + b"\x00"), "checksum"),                # other bytes
    (_Answer(200, BYTES[:-10]), "checksum"),                        # cut short
    (_Answer(200, BYTES + b"more"), "checksum"),                     # past its size
    (_Answer(200, BYTES, {"Content-Length": "999"}), "checksum"),    # says it is another
    (_Answer(404, b"no"), "download"),
])
def test_a_download_that_is_not_the_model_is_refused_and_removed(tmp_path, answer, why):
    model = _model(BYTES)
    get, _asked = _getter([answer])
    with pytest.raises(whisper.WhisperError) as e:
        whisper.download_model(model, tmp_path, get=get)
    assert e.value.code == why
    assert sorted(os.listdir(tmp_path)) == []                       # no .part, no model


@pytest.mark.parametrize("hop, why", [
    ("http://cdn-lfs.hf.co/x", "not_https"),
    ("https://evil.example/ggml-test.bin", "host"),
    ("https://huggingface.co.evil.example/x", "host"),
    ("https://user:pw@huggingface.co/x", "host"),
    ("file:///etc/passwd", "not_https"),
])
def test_a_redirect_off_https_or_away_from_hugging_face_is_refused(tmp_path, hop, why):
    get, asked = _getter([_Answer(302, location=hop)])
    with pytest.raises(whisper.WhisperError) as e:
        whisper.download_model(_model(BYTES), tmp_path, get=get)
    assert e.value.code == why and len(asked) == 1 and os.listdir(tmp_path) == []


def test_never_over_http_never_offline(tmp_path, monkeypatch):
    get, asked = _getter([])
    with pytest.raises(whisper.WhisperError) as e:
        whisper.download_model(_model(BYTES), tmp_path, get=get, base_url="http://huggingface.co/")
    assert e.value.code == "not_https" and asked == []
    monkeypatch.setattr(offline, "on", lambda: True)
    with pytest.raises(whisper.WhisperError) as e:
        whisper.download_model(_model(BYTES), tmp_path, get=get)
    assert e.value.code == "offline" and asked == []


def test_a_cancelled_download_leaves_nothing(tmp_path):
    get, _asked = _getter([_Answer(200, BYTES)])
    with pytest.raises(whisper.WhisperError) as e:
        whisper.download_model(_model(BYTES), tmp_path, get=get, cancelled=lambda: True)
    assert e.value.code == "cancelled" and os.listdir(tmp_path) == []


def test_only_hugging_faces_hosts():
    for ok in ("https://huggingface.co/x", "https://cdn-lfs.huggingface.co/x",
               "https://us.aws.cdn.hf.co/x", "https://cas-bridge.xethub.hf.co/x"):
        assert whisper.host_ok(ok), ok
    for bad in ("http://huggingface.co/x", "https://hf.co.example/x", "https://example.com/x",
                "https://xhuggingface.co/x", "ftp://huggingface.co/x", "https://[::1]/x"):
        assert not whisper.host_ok(bad), bad


# -- against a server on this computer, through the app's own request path ----------

def _tls_server(tmp_path, routes):
    from tests.test_net_advanced import _make_ca, _make_signed
    ca = _make_ca(tmp_path)
    cert = _make_signed(tmp_path, ca, "localhost", "srv")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802 - the server's name
            code, headers, body = routes.get(self.path, (404, {}, b"no"))
            self.send_response(code)
            for k, v in {"Content-Length": str(len(body)), **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, ca[0]


def test_a_download_from_a_server_with_a_redirect(tmp_path, monkeypatch):
    model = _model(BYTES)
    routes: dict = {}
    httpd, ca = _tls_server(tmp_path, routes)
    port = httpd.server_address[1]
    routes["/m/" + model.file] = (302, {"Location": f"https://localhost:{port}/cdn/blob"}, b"")
    routes["/cdn/blob"] = (200, {}, BYTES)
    routes["/cdn/plain"] = (302, {"Location": f"http://localhost:{port}/cdn/blob"}, b"")
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca)
    real = whisper.host_ok
    monkeypatch.setattr(whisper, "host_ok", lambda u: real(u) or u.startswith(f"https://localhost:{port}/"))
    try:
        path = whisper.download_model(model, tmp_path / "models",
                                      base_url=f"https://localhost:{port}/m/")
        assert path.read_bytes() == BYTES and whisper.model_ok(model, tmp_path / "models")
        # Another file under the same name: checked, refused, nothing kept.
        whisper.remove_model(model, tmp_path / "models")
        routes["/cdn/blob"] = (200, {}, BYTES[::-1])
        with pytest.raises(whisper.WhisperError) as e:
            whisper.download_model(model, tmp_path / "models", base_url=f"https://localhost:{port}/m/")
        assert e.value.code == "checksum" and os.listdir(tmp_path / "models") == []
        # A redirect down to plain http: not followed.
        routes["/m/" + model.file] = (302, {"Location": f"https://localhost:{port}/cdn/plain"}, b"")
        with pytest.raises(whisper.WhisperError) as e:
            whisper.download_model(model, tmp_path / "models", base_url=f"https://localhost:{port}/m/")
        assert e.value.code == "not_https"
    finally:
        httpd.shutdown()
        httpd.server_close()


# -- the subtitle's place ------------------------------------------------------------

def test_the_subtitle_never_overwrites_a_file(tmp_path):
    film = tmp_path / "Film (2001).mkv"
    film.write_bytes(b"x")
    (tmp_path / "Film (2001).sv.srt").write_text("mine")
    srt = tmp_path / "made.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHej\n")
    first, beside = whisper.place_srt(str(srt), str(film), "sv", False, None)
    assert beside and first == str(tmp_path / "Film (2001).sv (2).srt")
    second, _b = whisper.place_srt(str(srt), str(film), "sv", False, None)
    assert second == str(tmp_path / "Film (2001).sv (3).srt")
    assert (tmp_path / "Film (2001).sv.srt").read_text() == "mine"
    english, _b = whisper.place_srt(str(srt), str(film), "sv", True, None)
    assert english.endswith("Film (2001).en.srt")
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part")]


def test_a_folder_that_cannot_be_written_sends_it_to_the_cache(tmp_path, monkeypatch):
    film = tmp_path / "ro" / "film.mp4"
    film.parent.mkdir()
    film.write_bytes(b"x")
    srt = tmp_path / "made.srt"
    srt.write_text("1\n")
    real = whisper._write_new

    def refuse(folder, *a):
        if folder == str(film.parent):
            raise PermissionError(13, "read-only")
        return real(folder, *a)
    monkeypatch.setattr(whisper, "_write_new", refuse)
    path, beside = whisper.place_srt(str(srt), str(film), "en", False, str(tmp_path / "cache"))
    assert not beside and path == str(tmp_path / "cache" / "film.en.srt")


# -- a whole run, with stand-ins for the programs ------------------------------------

FAKE_WHISPER = """#!/bin/sh
while [ $# -gt 0 ]; do
  case $1 in --output-file) out=$2; shift ;; --model) model=$2; shift ;; esac
  shift
done
echo "whisper_full_with_state: auto-detected language: de (p = 0.9)" >&2
echo "whisper_print_progress_callback: progress =  50%" >&2
echo "[00:00:00.000 --> 00:00:01.000]  Geheim"
SLEEP
printf '1\\n00:00:00,000 --> 00:00:01,000\\nGeheim\\n' > "$out.srt"
"""


@pytest.fixture
def sound(monkeypatch):
    """A second of nothing as the sound of whatever is read."""
    class Read(Job):
        def __init__(self, source, to, form):
            super().__init__(source, to, form)
            Path(to).write_bytes(bytes(32044))
            self.code = 0

        def close(self):
            pass
    monkeypatch.setattr(own_convert, "look", lambda path: None)
    monkeypatch.setattr(own_convert, "Conversion", Read)


def _fakes(tmp_path, sleep=""):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    wc = bin_ / "whisper-cli"
    wc.write_text(FAKE_WHISPER.replace("SLEEP", sleep))
    wc.chmod(0o755)
    return str(wc)


@POSIX
def test_a_run_makes_the_subtitle_beside_the_file_and_leaves_no_sound_behind(tmp_path, sound):
    wc = _fakes(tmp_path)
    model = _model(BYTES)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / model.file).write_bytes(BYTES)
    film = tmp_path / "media" / "Film.mkv"
    film.parent.mkdir()
    film.write_bytes(b"x")
    said = []
    run = whisper.Run(video=str(film), program=wc, model=model,
                      work_base=str(tmp_path / "work"), fallback=str(tmp_path / "cache"),
                      models_base=tmp_path / "models", progress=lambda *a: said.append(a))
    result = run.start()
    assert result.beside and result.language == "de"
    assert Path(result.path) == film.parent / "Film.de.srt" and "Geheim" in Path(result.path).read_text()
    assert [s for s, _p, _l in said][:3] == [whisper.CHECK, whisper.SOUND, whisper.WORDS]
    assert any(p == 50 for _s, p, _l in said)
    assert os.listdir(tmp_path / "work") == []                    # the sound read out is gone
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "work").st_mode) == 0o700


@POSIX
def test_a_run_with_a_changed_model_does_not_start(tmp_path):
    wc = _fakes(tmp_path)
    model = _model(BYTES)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / model.file).write_bytes(BYTES[::-1])
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    run = whisper.Run(video=str(film), program=wc, model=model,
                      work_base=str(tmp_path / "work"), fallback=None, models_base=tmp_path / "models")
    with pytest.raises(whisper.WhisperError) as e:
        run.start()
    assert e.value.code == "no_model" and not (tmp_path / "work").exists()


@POSIX
def test_a_cancelled_run_ends_its_program_and_leaves_nothing(tmp_path, sound):
    wc = _fakes(tmp_path, sleep="exec sleep 30")
    model = _model(BYTES)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / model.file).write_bytes(BYTES)
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    run = whisper.Run(video=str(film), program=wc, model=model,
                      work_base=str(tmp_path / "work"), fallback=None, models_base=tmp_path / "models",
                      progress=lambda s, p, _l: run.cancel() if p == 50 else None)
    with pytest.raises(whisper.WhisperError) as e:
        run.start()
    assert e.value.code == "cancelled"
    assert os.listdir(tmp_path / "work") == [] and not list(tmp_path.glob("*.srt"))


# -- in the window -------------------------------------------------------------------

def _window(url=None, last=None):
    from dopeiptv.ui.mw_whisper import _WhisperMixin

    class W(_WhisperMixin):
        VIDEO_EXTS = (".mkv", ".mp4", ".ts")

    w = W()
    w._whisper_prog = "/usr/bin/whisper-cli"
    w.player = type("P", (), {"current_url": url})()
    w._last_playback = last or {}
    return w


def test_offered_for_a_local_video_and_never_while_private(tmp_path):
    film = str(tmp_path / "film.mkv")
    w = _window(film, {"kind": "local", "key": film, "url": film, "title": "Film"})
    try:
        assert w._whisper_offered(film, "local", film)
        assert w._whisper_offered("file://" + film, "local", film)
        assert w._whisper_playing() == (film, "local", film, "Film")
        assert not w._whisper_offered("http://host/film.mkv", "local")
        assert not w._whisper_offered(film, "local", video=False)
        # Private viewing on: nothing offered, nothing for what plays.
        privacy.set_private(True)
        assert not w._whisper_offered(film, "local", film) and w._whisper_playing() is None
        # A playback that began privately stays private once it is turned off.
        privacy.playback_started("local", film)
        privacy.set_private(False)
        assert w._whisper_playing() is None
        assert not w._whisper_offered(film, "local", film)
        privacy.playback_stopped()
        assert w._whisper_offered(film, "local", film)
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()
    # No program: never offered.
    w._whisper_prog = None
    assert not w._whisper_offered(film, "local", film)
    # A stream that plays is no file of the person's; music has no words.
    assert _window("http://host/live/1.ts", {"kind": "live"})._whisper_playing() is None
    assert _window(str(tmp_path / "a.flac"), {"kind": "local"})._whisper_playing() is None


def test_private_viewing_stops_a_run(monkeypatch):
    import dopeiptv.ui.mw_whisper as mw
    said = []

    class Hub:
        def note(self, text, **_k):
            said.append(text)
    monkeypatch.setattr(mw, "hub_of", lambda _w: Hub())
    w = _window()
    w._whisper_run = type("R", (), {"cancel": lambda self: said.append("cancelled")})()
    w._whisper_private_on()
    assert said[0] == "cancelled" and len(said) == 2
    src = (ROOT / "dopeiptv" / "ui" / "mw_privacy.py").read_text(encoding="utf-8")
    assert "_whisper_private_on()" in src


def test_the_model_chosen_is_this_computers():
    from dopeiptv.core import backup, sync
    assert not sync.syncable(whisper.MODEL_KEY)
    assert whisper.MODEL_KEY in sync.SETTINGS_DENY
    assert whisper.MODEL_KEY in backup._LEFT_OUT


def test_every_model_has_its_words():
    from dopeiptv.i18n import _STRINGS
    for m in whisper.models():
        assert m.words in _STRINGS


# -- built from pinned source --------------------------------------------------------

BUILD = ROOT / "packaging" / "whisper" / "build.sh"


def _pin() -> dict:
    return json.loads((ROOT / "packaging" / "build-inputs.json").read_text(encoding="utf-8"))["git"]["whisper-cpp"]


def test_the_source_is_pinned_by_its_tags_commit():
    pin = _pin()
    assert pin["url"] == "https://github.com/ggml-org/whisper.cpp.git"
    assert re.fullmatch(r"v\d+\.\d+\.\d+", pin["tag"]) and re.fullmatch(r"[0-9a-f]{40}", pin["commit"])
    text = BUILD.read_text(encoding="utf-8")
    assert '"$PINS" clone whisper-cpp "$SRC"' in text      # which checks the commit
    # The Flatpak builds that very commit.
    flat = (ROOT / "packaging" / "flatpak" / "io.github.slimture.dopeIPTV.yaml").read_text(encoding="utf-8")
    block = flat.split("  - name: whisper-cpp\n", 1)[1].split("\n  - name: ", 1)[0]
    assert f"tag: {pin['tag']}" in block and f"commit: {pin['commit']}" in block
    assert flat.index("  - name: whisper-cpp\n") < flat.index("  - name: dopeiptv\n")


def test_the_build_is_for_every_processor_and_reaches_nothing():
    text = BUILD.read_text(encoding="utf-8")
    flat = (ROOT / "packaging" / "flatpak" / "io.github.slimture.dopeIPTV.yaml").read_text(encoding="utf-8")
    block = flat.split("  - name: whisper-cpp\n", 1)[1].split("\n  - name: ", 1)[0]
    for flag in ("-DGGML_NATIVE=OFF", "-DGGML_CUDA=OFF", "-DGGML_VULKAN=OFF", "-DWHISPER_CURL=OFF",
                 "-DWHISPER_SDL2=OFF", "-DGGML_OPENMP=OFF", "-DGGML_RPC=OFF",
                 "-DGGML_BACKEND_DL=ON", "-DGGML_CPU_ALL_VARIANTS=ON"):
        assert flag in text, flag
        assert flag in block, flag
    # Metal on the Mac alone.
    mac = text.split("  macos)", 1)[1].split(";;", 1)[0]
    assert "-DGGML_METAL=ON" in mac and "-DGGML_METAL=OFF" in text.split("  linux)", 1)[1].split(";;", 1)[0]
    # Nothing it builds fetches anything itself.
    assert not re.search(r"\b(curl|wget)\b", text)
    for opt in ("--output-srt", "--output-file", "--language", "--translate", "--model"):
        assert f'"{opt}"' in text
    if sys.platform != "win32":
        assert subprocess.run(["bash", "-n", str(BUILD)]).returncode == 0


def test_the_build_knows_windows_line_ends_and_older_compilers(tmp_path):
    """Linux on ARM's packages had no whisper-cli: its compiler knows no
    SME. (Windows' neither: Python's line end stayed in the tag, which the
    script no longer reads.)"""
    text = BUILD.read_text(encoding="utf-8")
    assert "-T ClangCL" in text.split("  windows)", 1)[1].split(";;", 1)[0]
    drop = re.search(r"sed -i ('[^']+') ", text).group(1).strip("'")
    lines = tmp_path / "CMakeLists.txt"
    keep = "            ggml_add_cpu_backend_variant(armv8.6_2    DOTPROD SVE MATMUL_INT8 SVE2)\n"
    lines.write_text(keep + "            ggml_add_cpu_backend_variant(armv9.2_1    DOTPROD SVE SME)\n"
                     + "            ggml_add_cpu_backend_variant(armv9.2_2    DOTPROD SVE SVE2 SME)\n",
                     encoding="utf-8")
    if sys.platform.startswith("linux"):
        subprocess.run(["sed", "-i", drop, str(lines)], check=True)
        assert lines.read_text(encoding="utf-8") == keep


def test_every_package_builds_it():
    release = workflows.read("release.yml")
    for job, after in (("linux-bundle", "macos-dmg"), ("macos-dmg", "windows-zip"),
                       ("windows-zip", "flatpak")):
        part = release.split(f"\n  {job}:\n", 1)[1].split(f"\n  {after}:\n", 1)[0]
        assert "bash packaging/whisper/build.sh" in part, job
        assert "DOPEIPTV_WHISPER_DIR=" in part, job
        assert part.index("packaging/whisper/build.sh") < part.index("pyinstaller --noconfirm"), job
    win = release.split("\n  windows-zip:\n", 1)[1].split("\n  flatpak:\n", 1)[0]
    assert "WHISPER_CMAKE_ARCH: ${{ matrix.cmake_arch }}" in win
    flat = release.split("\n  flatpak:\n", 1)[1]
    assert "w.program() == w.FLATPAK_PROGRAM" in flat


def test_every_package_bundles_it():
    for spec in ("dopeiptv.spec", "dopeiptv-mac.spec", "dopeiptv-win.spec"):
        text = (ROOT / spec).read_text(encoding="utf-8")
        assert "def _find_whisper():" in text and "WHISPER_BINARIES" in text, spec
        assert 'os.environ.get("DOPEIPTV_WHISPER_DIR")' in text, spec
    assert whisper.FLATPAK_PROGRAM == "/app/bin/whisper-cli"


def test_tv_modes_options_make_them_with_no_window_to_fill_in(tmp_path, monkeypatch):
    """TV mode's Options: a tile shown while a video file of this computer
    plays, its line the speech model; pressed, subtitles made with the
    language found out by itself, not translated, Settings' model - the
    model's download asked as TV mode asks (the window's _choice_dialog:
    TvAsk, or the phone's), never in the window's own small box."""
    import dopeiptv.ui.mw_whisper as mw
    from dopeiptv.i18n import tr

    class _NoBox:
        def __getattr__(self, name):
            raise AssertionError(f"the window's own box ({name}) in TV mode")
    monkeypatch.setattr(mw, "message_box", _NoBox())
    film = str(tmp_path / "film.mkv")
    w = _window(film, {"kind": "local", "key": film, "url": film, "title": "Film"})
    w.settings = type("S", (), {"value": lambda self, k, d=None: d,
                                "setValue": lambda self, k, v: None})()
    asked, started, fetched, told = [], [], [], []
    w._choice_dialog = lambda title, text, options, *a, **k: (asked.append((title, options)), 0)[1]
    w._whisper_start = lambda *a: started.append(a)
    w._whisper_get_model = lambda model, then=None, done=None, ask=None: fetched.append(
        (model.key, ask("t", "x", "yes", "no"), then))
    w._tv_whisper_changed = lambda: told.append(1)
    small = whisper.model_by_key(whisper.DEFAULT_MODEL)

    shown, line, on = w._whisper_tv_tile()
    assert shown and on and line == tr(small.words)
    # The model here: started at once, as the window's Start would.
    monkeypatch.setattr(whisper, "on_disk", lambda *a, **k: [(small, small.size)])
    w._whisper_tv_make()
    assert started == [(film, "local", film, "Film", small, "auto", False)] and not asked
    # Not here: its download asked as TV mode asks, then the same start.
    started.clear()
    monkeypatch.setattr(whisper, "on_disk", lambda *a, **k: [])
    w._whisper_tv_make()
    assert fetched and fetched[0][0] == small.key and fetched[0][1] is True
    assert asked and asked[-1][1][0] == ("yes", "primary")
    fetched[0][2]()
    assert started == [(film, "local", film, "Film", small, "auto", False)]
    # Offline: said, nothing fetched.
    fetched.clear()
    monkeypatch.setattr(offline, "on", lambda: True)
    w._whisper_tv_make()
    assert not fetched and asked[-1][0] == tr("whisper_title")
    # While subtitles are being made: how far, not to be pressed; TV told.
    monkeypatch.setattr(offline, "on", lambda: False)
    monkeypatch.setattr(mw, "hub_of", lambda _w: type("H", (), {"update": lambda *a, **k: None})())
    w._whisper_run, w._whisper_token = object(), 5
    w._whisper_progress(5, "Film", whisper.WORDS, 42, None)
    assert w._whisper_pct == 42 and told
    assert w._whisper_tv_tile() == (True, tr("opt_percent", n=42), False)
    w._whisper_tv_make()
    assert not fetched
    w._whisper_run = None
    # Nothing of the person's plays: no tile.
    w.player.current_url = "http://host/live/1.ts"
    assert w._whisper_tv_tile()[0] is False
    # TV mode's screen has the tile and presses it through the window.
    src = (ROOT / "dopeiptv" / "ui" / "tv_mode.py").read_text(encoding="utf-8")
    assert '("whisper", tr("whisper_title"))' in src and "w._whisper_tv_make" in src
    assert "def refresh_whisper" in src


def test_settings_says_a_model_downloaded_and_removes_it(tmp_path, monkeypatch):
    """Settings' rows: a model downloaded there says so at once, with Remove
    - the rows read the models on the disk by their key - and Remove takes
    it away again."""
    import dopeiptv.ui.mw_whisper as mw
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

    from dopeiptv.i18n import tr
    app = QApplication.instance() or QApplication([])
    m = _model(BYTES, "base")
    monkeypatch.setattr(whisper, "MODELS", (m,))
    monkeypatch.setattr(whisper, "models_dir", lambda base=None: tmp_path)
    monkeypatch.setattr(offline, "on", lambda: False)
    real = whisper.download_model
    monkeypatch.setattr(whisper, "download_model",
                        lambda model, **kw: real(model, get=lambda *a, **k: _Answer(body=BYTES), **kw))
    monkeypatch.setattr(mw.message_box, "confirm", lambda *a, **k: True)
    hub = type("Hub", (), {"start": lambda *a, **k: 1, "update": lambda *a, **k: None,
                           "finish": lambda *a, **k: None, "fail": lambda *a, **k: None,
                           "cancel": lambda *a, **k: None})()
    monkeypatch.setattr(mw, "hub_of", lambda _w: hub)
    ran = []
    monkeypatch.setattr(mw, "on_gui_thread", lambda fn, *a: ran.append((fn, a)))
    w = _window()
    owner = QWidget()
    card = mw._WhisperCard(w, owner)
    state, button = QLabel(""), QPushButton("")
    card.add(m, state, button)
    card.refresh()
    assert button.text() == tr("dl_download")
    button.click()
    deadline = time.monotonic() + 10
    while not any(fn == w._whisper_dl_over for fn, _a in ran) and time.monotonic() < deadline:
        time.sleep(0.01)
    for fn, a in ran:
        fn(*a)
    assert mw.downloaded() == {"base": len(BYTES)}
    assert state.text() == tr("whisper_model_on", size=mw.size_words(len(BYTES)))
    assert button.text() == tr("btn_remove") and button.isEnabled()
    button.click()
    assert mw.downloaded() == {} and button.text() == tr("dl_download")
    owner.deleteLater()
    assert app is not None
