"""A DVB tuner of this computer's own as a source (core/dvb_tuner.py,
providers/dvb.py, ui/dvb_fields.py): the channels file read strictly, the
system's dvbv5 tools started with an argument list - options first, what
they read after ``--`` -, the kind offered only on Linux with a frontend,
the tools missing said plainly, and every program ended: Stop, a search
given up, the app closing. The tools are fakes - scripts of this test's."""
from __future__ import annotations

import os
import stat
import sys
import threading
import time

import pytest

from dopeiptv.core import app_folders, connections, dvb_tuner, dvr_ingest
from dopeiptv.core.dvr_ingest import NotAStream
from dopeiptv.i18n import LocalizedError, tr

SAMPLE = """# a dvbv5-scan file
[SVT1 HD]
\tSERVICE_ID = 1010
\tVIDEO_PID = 1011
\tAUDIO_PID = 1012 1013
\tFREQUENCY = 538000000
\tMODULATION = QAM/256
\tBANDWIDTH_HZ = 8000000
\tINVERSION = AUTO
\tCODE_RATE_HP = 2/3
\tGUARD_INTERVAL = 1/8
\tTRANSMISSION_MODE = 32K
\tSTREAM_ID = 0
\tVCHANNEL = 1.1
\tDELIVERY_SYSTEM = DVBT2

[P1]
\tSERVICE_ID = 2001
\tVIDEO_PID = 0
\tAUDIO_PID = 2002
\tFREQUENCY = 538000000
\tDELIVERY_SYSTEM = DVBT2

[SVT1 HD again]
\tSERVICE_ID = 1010
\tFREQUENCY = 538000000
\tSTREAM_ID = 0
\tDELIVERY_SYSTEM = DVBT2

[An ATSC one]
\tSERVICE_ID = 3
\tFREQUENCY = 600000000
\tDELIVERY_SYSTEM = ATSC

[No service]
\tFREQUENCY = 538000000
\tDELIVERY_SYSTEM = DVBT

[Odd lines]
\tSERVICE_ID = 77
\tFREQUENCY = 474000000
\tDELIVERY_SYSTEM = DVBT
\tlower = 1
\tEVIL = $(touch /tmp/x)
\tALSO = a;b
\tSERVICE_ID = 78
"""


# -- the channels file ----------------------------------------------------------------

def test_the_channels_file_is_read_strictly():
    found = dvb_tuner.parse_channels(SAMPLE.encode())
    assert [c.name for c in found] == ["SVT1 HD", "P1", "Odd lines"]
    svt, p1, odd = found
    assert svt.family == "t" and svt.key == "t-538000000-0-x-0-1010"
    assert svt.number == 1 and not svt.radio
    assert p1.radio and p1.number == 0
    # A key or a value outside its characters is left out, a key twice once.
    props = dict(odd.props)
    assert "lower" not in props and "EVIL" not in props and "ALSO" not in props
    assert props["SERVICE_ID"] == "77"
    assert dvb_tuner.parse_channels(dvb_tuner.channels_text(found)) == found


def test_a_satellite_channel_is_told_apart_by_its_polarisation():
    text = ("[A]\nSERVICE_ID = 1\nFREQUENCY = 11766000\nPOLARIZATION = HORIZONTAL\n"
            "DELIVERY_SYSTEM = DVBS2\n[B]\nSERVICE_ID = 1\nFREQUENCY = 11766000\n"
            "POLARIZATION = VERTICAL\nDELIVERY_SYSTEM = DVBS\n")
    a, b = dvb_tuner.parse_channels(text)
    assert a.family == b.family == "s" and a.key != b.key
    assert a.key.split("-")[3] == "h" and b.key.split("-")[3] == "v"


@pytest.mark.parametrize("bad", [
    "", "\x00" * 100, "[]\nSERVICE_ID = 1\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
    "SERVICE_ID = 1\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
    "[x]\nSERVICE_ID = 0\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
    "[x]\nSERVICE_ID = 65536\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
    "[x]\nSERVICE_ID = 1\nFREQUENCY = 123456789012\nDELIVERY_SYSTEM = DVBT\n",
    "[x]\nSERVICE_ID = ٣\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
    "[a\x1bb]\nSERVICE_ID = 1\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n",
])
def test_what_is_no_channel_is_none(bad):
    assert dvb_tuner.parse_channels(bad) == []


def test_the_channels_file_is_bounded():
    one = "[c{}]\nSERVICE_ID = {}\nFREQUENCY = 474000000\nDELIVERY_SYSTEM = DVBT\n"
    many = "".join(one.format(i, i % 65535 + 1) for i in range(dvb_tuner.MAX_CHANNELS + 50))
    if len(many) <= dvb_tuner.MAX_BYTES:
        assert len(dvb_tuner.parse_channels(many)) <= dvb_tuner.MAX_CHANNELS
    assert dvb_tuner.parse_channels(b"#" * (dvb_tuner.MAX_BYTES + 1)) == []
    keys = "".join(f"K{i} = 1\n" for i in range(dvb_tuner.MAX_KEYS * 2))
    (ch,) = dvb_tuner.parse_channels(
        "[x]\nSERVICE_ID = 1\nFREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n" + keys)
    assert len(ch.props) == dvb_tuner.MAX_KEYS
    assert len(dvb_tuner.parse_channels(f"[{'n' * (dvb_tuner.NAME_MAX + 1)}]\nSERVICE_ID = 1\n"
                                        "FREQUENCY = 1\nDELIVERY_SYSTEM = DVBT\n")) == 0


def test_the_tune_file_names_only_the_app_and_the_channel_s_own_values():
    (ch,) = dvb_tuner.parse_channels("[Kanal; rm -rf]\nSERVICE_ID = 5\nFREQUENCY = 474000000\n"
                                     "DELIVERY_SYSTEM = DVBT\n")
    text = dvb_tuner.tune_text(ch)
    assert text.startswith(f"[{dvb_tuner.TUNE_NAME}]\n") and "rm -rf" not in text


# -- addresses and arguments ------------------------------------------------------------

def test_a_channel_s_address_names_the_tuner_and_nothing_on_the_network():
    server = dvb_tuner.server_of(1, 0)
    url = dvb_tuner.stream_url(server, "0123456789abcdef", "t-474000000-0-x-0-5")
    w = dvb_tuner.where(url)
    assert (w.adapter, w.frontend, w.fid, w.key) == (1, 0, "0123456789abcdef", "t-474000000-0-x-0-5")
    assert w.device.endswith("/adapter1/frontend0")
    assert dvb_tuner.is_tuner(url) and not dvb_tuner.is_tuner("http://x/adapter1")
    for bad in ("dvbtuner://evil.example/adapter0/frontend0", "dvbtuner://localhost/adapter0/frontend0/../x",
                "dvbtuner://localhost/adapter0/frontend0/ZZ/key", "file:///dev/dvb/adapter0/frontend0"):
        assert dvb_tuner.where(bad) is None
    # One tuner, one channel: counted as a connection of its own.
    assert connections.is_network(url)
    assert connections.own_limit({connections.OWN_KEY: "1"}) == 1


def test_the_tools_get_their_options_first_and_what_they_read_after_a_double_dash():
    w = dvb_tuner.Where(2, 1)
    scan = dvb_tuner.scan_args("/usr/bin/dvbv5-scan", w, "t", "/data/out.conf", "-se-Stockholm")
    assert scan == ["/usr/bin/dvbv5-scan", "-a", "2", "-f", "1", "-o", "/data/out.conf", "--",
                    "-se-Stockholm"]
    dish = dvb_tuner.scan_args("dvbv5-scan", w, "s", "o", "Astra-19.2E")
    assert dish[dish.index("-l") + 1] == dvb_tuner.LNB and dish.index("-l") < dish.index("--")
    zap = dvb_tuner.zap_args("/usr/bin/dvbv5-zap", w, "c", "/data/.tune-x.conf")
    assert zap == ["/usr/bin/dvbv5-zap", "-a", "2", "-f", "1", "-c", "/data/.tune-x.conf", "-p",
                   "-o", "-", "--", dvb_tuner.TUNE_NAME]


# -- offered where it can be ---------------------------------------------------------

def _dev(tmp_path, *names):
    root = tmp_path / "dev"
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"")
    root.mkdir(exist_ok=True)
    return str(root)


def test_offered_only_on_linux_outside_the_flatpak_with_a_frontend(tmp_path):
    root = _dev(tmp_path, "adapter0/frontend0", "adapter0/demux0", "adapter1/frontend1")
    assert dvb_tuner.tuners(root) == [(0, 0), (1, 1)]
    assert dvb_tuner.offered("linux", {}, root)
    for platform in ("darwin", "win32"):
        assert not dvb_tuner.offered(platform, {}, root)
    assert not dvb_tuner.offered("linux", {"FLATPAK_ID": "io.github.slimture.dopeIPTV"}, root)
    assert not dvb_tuner.offered("linux", {}, _dev(tmp_path / "none", "adapter0/demux0"))
    assert not dvb_tuner.offered("linux", {}, str(tmp_path / "missing"))


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_guide_and_the_forms_leave_it_out_where_it_is_not_offered(app, monkeypatch):
    from PyQt6.QtWidgets import QComboBox

    from dopeiptv.ui import box_finder, welcome
    for there in (False, True):
        monkeypatch.setattr(dvb_tuner, "offered", lambda *a, _t=there, **k: _t)
        assert ("dvb" in welcome.family_kinds(welcome.BOX)) is there
        combo = QComboBox()
        box_finder.add_box_kinds(combo)
        assert (combo.findData("dvb") >= 0) is there
    # A source of it edited keeps its kind wherever it is edited.
    monkeypatch.setattr(dvb_tuner, "offered", lambda *a, **k: False)
    combo = QComboBox()
    box_finder.add_box_kinds(combo, "dvb")
    assert combo.findData("dvb") >= 0


def test_without_the_tools_it_says_which_package_and_offers_nothing_more(app, monkeypatch, tmp_path):
    words = tr("dvb_tools_missing")
    assert "v4l-utils" in words and "dvb-tools" in words and "dvbv5-zap" in words
    monkeypatch.setattr(dvb_tuner, "tool", lambda name: None)
    assert dvb_tuner.missing_tools() == ["dvbv5-scan", "dvbv5-zap"]
    monkeypatch.setattr(dvb_tuner, "DEV", _dev(tmp_path, "adapter0/frontend0"))
    from dopeiptv.providers.dvb import DvbClient
    client = DvbClient(dvb_tuner.server_of(0, 0))
    with pytest.raises(LocalizedError) as e:
        client.authenticate()
    assert e.value.key == "dvb_tools_missing"
    from dopeiptv.ui.dvb_fields import DvbFields
    fields = DvbFields()
    assert fields.problem() == "dvb_tools_missing" and fields.note.text() == words
    for w in (fields.tuner, fields.system, fields.region):
        assert not w.isVisibleTo(fields)


def test_the_first_run_guide_adds_a_tuner_with_its_own_fields(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QMainWindow

    from dopeiptv.ui import welcome
    region = str(tmp_path / "se-Stockholm")
    monkeypatch.setattr(dvb_tuner, "offered", lambda *a, **k: True)
    monkeypatch.setattr(dvb_tuner, "tuners", lambda *a, **k: [(0, 0)])
    monkeypatch.setattr(dvb_tuner, "tool", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(dvb_tuner, "scan_files", lambda family, *a: [region] if family == "t" else [])
    s = QSettings("dopeIPTV-test", "welcome-dvb")
    s.clear()
    win, got = QMainWindow(), []
    ov = welcome.WelcomeOverlay(win, settings=s, on_connect=lambda *a: got.append(a),
                                on_explore=lambda: None, on_language_change=lambda c: None,
                                on_demo=lambda: None, on_files=lambda: None)
    ov._stack.setCurrentIndex(welcome.PAGE_CHOOSE)
    ov._cards[welcome.BOX].click()
    ov._set_kind("dvb")
    page = ov._stack.widget(welcome.PAGE_FORM)
    assert ov._c_title.text() == tr("playlist_kind_dvb")
    assert ov._dvb.isVisibleTo(page)
    for w in (ov._server, ov._user, ov._pw, ov._finder.row, ov._presets):
        assert not w.isVisibleTo(page)
    ov._c_connect.click()
    (server, user, pw, kind, name, _mac, _signed, extra) = got[0]
    assert (server, user, pw, kind, name) == (dvb_tuner.server_of(0, 0), "", "", "dvb", "DVB-T")
    options = extra["options"]
    assert options["dvb_system"] == "t" and options["dvb_scan"] == region and options["dvb_scan_id"]
    assert connections.own_limit(options) == 1
    assert ov._k_step.text() == tr("dvb_scanning")
    win.deleteLater()


# -- the programs, with fake tools ------------------------------------------------------

posix = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the dvbv5 tools are Linux's")

ZAP_OK = """#!{py}
import os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
open(os.path.join(here, "zap-argv"), "w").write("\\n".join(sys.argv[1:]))
open(os.path.join(here, "zap-tune"), "w").write(open(sys.argv[sys.argv.index("-c") + 1]).read())
try:
    while True:
        sys.stdout.buffer.write(b"\\x47" + bytes(187) * 1)
        sys.stdout.buffer.flush()
        time.sleep(0.01)
except (BrokenPipeError, OSError):
    pass
"""
ZAP_BUSY = """#!{py}
import sys
sys.stderr.write("ERROR    FE_SET_PROPERTY: Device or resource busy\\n")
sys.exit(1)
"""
SCAN = """#!{py}
import os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
open(os.path.join(here, "scan-argv"), "w").write("\\n".join(sys.argv[1:]))
if os.path.exists(os.path.join(here, "slow")):
    time.sleep(60)
open(sys.argv[sys.argv.index("-o") + 1], "w").write({sample!r})
"""


class Here:
    def __init__(self, tmp_path, monkeypatch):
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.dev = _dev(tmp_path, "adapter0/frontend0")
        self.data = tmp_path / "data"
        self.tools: dict[str, str] = {}
        monkeypatch.setattr(dvb_tuner, "DEV", self.dev)
        monkeypatch.setattr(app_folders, "data", lambda: self.data)
        monkeypatch.setattr(dvb_tuner, "tool", lambda name: self.tools.get(name))
        self.region = tmp_path / "se-Stockholm"
        self.region.write_text("[CHANNEL]\n\tDELIVERY_SYSTEM = DVBT\n")

    def tool(self, name: str, text: str) -> str:
        path = self.bin / name
        path.write_text(text.format(py=sys.executable, sample=SAMPLE))
        path.chmod(0o700)
        self.tools[name] = str(path)
        return str(path)

    def channel(self) -> str:
        """A kept channels file and the address of its first channel."""
        w = dvb_tuner.Where(0, 0)
        fid = dvb_tuner.family_id(w, "t", str(self.region), "s1")
        (dvb_tuner.folder() / f"{fid}.conf").write_text(SAMPLE)
        return dvb_tuner.stream_url(dvb_tuner.server_of(0, 0), fid, "t-538000000-0-x-0-1010")


@pytest.fixture
def here(tmp_path, monkeypatch):
    return Here(tmp_path, monkeypatch)


@posix
def test_a_channel_plays_from_dvbv5_zap_and_ends_with_stop(here):
    here.tool("dvbv5-zap", ZAP_OK)
    url = here.channel()
    assert dvb_tuner.problem(url) == "" and dvb_tuner.refusal(url) == ""
    resp = dvr_ingest.open_for(None, url)        # the rewind buffer's one way in
    assert isinstance(resp, dvb_tuner._Tuned)
    chunks = resp.iter_content(188 * 4)
    assert next(chunks)[:1] == b"\x47"
    argv = (here.bin / "zap-argv").read_text().split("\n")
    assert argv[:4] == ["-a", "0", "-f", "0"] and argv[-2:] == ["--", dvb_tuner.TUNE_NAME]
    assert "-o" in argv and argv[argv.index("-o") + 1] == "-"
    assert url not in " ".join(argv)
    tune = (here.bin / "zap-tune").read_text()
    assert tune.startswith(f"[{dvb_tuner.TUNE_NAME}]") and "SVT1" not in tune
    assert stat.S_IMODE(os.stat(dvb_tuner.folder()).st_mode) == 0o700
    resp.close()
    assert resp.proc.poll() is not None and resp.proc not in dvb_tuner._LIVE
    assert not os.path.exists(resp.tune)
    t0 = time.monotonic()
    list(chunks)                                  # its reader sees the end at once
    assert time.monotonic() - t0 < 5


@posix
def test_a_busy_tuner_is_said_plainly_and_its_program_ended(here):
    here.tool("dvbv5-zap", ZAP_BUSY)
    url = here.channel()
    resp = dvb_tuner.open_stream(url)
    with pytest.raises(NotAStream):
        list(resp.iter_content(4096))
    resp.close()
    assert resp.proc.poll() is not None
    assert dvb_tuner.words(url) == tr("err_dvb_busy")


@posix
def test_a_stick_pulled_out_or_a_channel_gone_starts_nothing(here):
    marker = here.bin / "zap-argv"
    here.tool("dvbv5-zap", ZAP_OK)
    url = here.channel()
    os.unlink(os.path.join(here.dev, "adapter0/frontend0"))
    assert dvb_tuner.problem(url) == "err_dvb_gone"
    assert dvb_tuner.refusal(url) == tr("err_dvb_gone")
    with pytest.raises(NotAStream):
        dvb_tuner.open_stream(url)
    assert not marker.exists()
    os.makedirs(os.path.join(here.dev, "adapter0"), exist_ok=True)
    open(os.path.join(here.dev, "adapter0/frontend0"), "wb").close()
    gone = url.rsplit("/", 1)[0] + "/t-538000000-0-x-0-9999"
    assert dvb_tuner.problem(gone) == "err_dvb_channel"
    del here.tools["dvbv5-zap"]
    assert dvb_tuner.problem(url) == "dvb_tools_missing"


@posix
def test_the_app_closing_ends_every_tuner_program(here):
    here.tool("dvbv5-zap", ZAP_OK)
    resp = dvb_tuner.open_stream(here.channel())
    assert resp.proc.poll() is None
    dvb_tuner.stop_all()
    assert resp.proc.poll() is not None and not dvb_tuner._LIVE
    resp.close()


@posix
def test_the_first_login_scans_and_keeps_the_channels_privately(here):
    here.tool("dvbv5-scan", SCAN)
    here.tool("dvbv5-zap", ZAP_OK)
    from dopeiptv.providers.client import make_client
    row = {"id": "dvb1", "kind": "dvb", "name": "DVB-T", "server": dvb_tuner.server_of(0, 0),
           "options": {"dvb_system": "t", "dvb_scan": str(here.region), "dvb_scan_id": "s1",
                       connections.OWN_KEY: "1"}}
    client = make_client(row)
    assert client.max_connections == 1
    client.authenticate()
    argv = (here.bin / "scan-argv").read_text().split("\n")
    assert argv[-2:] == ["--", str(here.region)] and argv.index("-o") < argv.index("--")
    rows = client.live_streams()
    assert sorted(r["name"] for r in rows) == ["Odd lines", "P1", "SVT1 HD"]
    for r in rows:
        url = client.live_url(r["stream_id"])
        assert dvb_tuner.where(url) is not None and dvb_tuner.channel_of(dvb_tuner.where(url))
    assert client.guide_note == tr("dvb_no_guide")
    kept = [p for p in dvb_tuner.folder().iterdir() if p.suffix == ".conf"]
    assert len(kept) == 1 and stat.S_IMODE(os.stat(kept[0]).st_mode) == 0o600
    # A list asked for by the way - another scan id, never logged in - scans nothing.
    os.unlink(here.bin / "scan-argv")
    other = make_client(dict(row, options=dict(row["options"], dvb_scan_id="s2")))
    assert other.live_streams() == []
    assert not (here.bin / "scan-argv").exists()


@posix
def test_a_search_given_up_ends_its_program(here):
    here.tool("dvbv5-scan", SCAN)
    (here.bin / "slow").write_text("")
    scanner = dvb_tuner.Scanner()
    got: dict = {}

    def run():
        try:
            scanner.run(dvb_tuner.Where(0, 0), "t", str(here.region), dvb_tuner.folder() / "x.conf")
        except dvb_tuner.TunerError as e:
            got["key"] = e.key

    t = threading.Thread(target=run)
    t.start()
    for _ in range(100):
        if (here.bin / "scan-argv").exists():
            break
        time.sleep(0.05)
    scanner.stop()
    t.join(10)
    assert not t.is_alive() and got["key"] == "err_dvb_scan_failed"
    assert not dvb_tuner._LIVE
    assert not [p for p in dvb_tuner.folder().iterdir() if p.name.startswith(".scan-")]
    assert not (dvb_tuner.folder() / "x.conf").exists()


def test_the_remote_api_s_share_never_sends_a_tuner_address_on():
    """Another device cannot open a tuner's channel by its address: the
    share's redirect gives none (404) rather than a dvbtuner:// one."""
    from dopeiptv.services.share import Share

    class _Tuner:
        def live_streams(self, *_a, **_k):
            return [{"stream_id": "a1", "name": "One", "category_id": "1"}]

        def live_categories(self, *_a, **_k):
            return [{"category_id": "1", "category_name": "TV"}]

        def live_url(self, sid, _ext="ts"):
            return dvb_tuner.stream_url(dvb_tuner.server_of(0, 0), "0" * 16, "one")

    sh = Share(lambda: [{"id": "d", "name": "Stick", "kind": "dvb"}], make_client=lambda _pl: _Tuner())
    assert sh.stream_url("d", "a1") is None
