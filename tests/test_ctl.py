"""dopeiptvctl (dopeiptv/ctl.py): the home server's API from this computer's
terminal - status, devices and their revocation, pair new - over loopback
alone with the server's credential of its run, its certificate and pin
checked; nothing secret in its arguments; a server not running, a key that
is not the server's or a credential that does not read said plainly."""
from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dopeiptv import ctl
from dopeiptv.core import server_identity
from dopeiptv.core import server_pair as sp
from dopeiptv.core.commands import ctl_arguments
from dopeiptv.services import server_api as sa
from tests.test_server_api import _pair, served  # noqa: F401 - the fixture
from tests.port_util import free_port

ROOT = Path(__file__).resolve().parent.parent


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def _run(api, *argv, tty=False):
    out, err = (_Terminal() if tty else io.StringIO()), io.StringIO()
    code = ctl.main(list(argv), folder=api.folder, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_status_says_the_tuners_and_json_is_the_api_s_own(served):  # noqa: F811
    _home, api, host, _s = served
    host.recs = {"now": [{"title": "News\x1b[2J", "state": "recording"}], "next": [], "more": 2}
    code, out, err = _run(api, "status")
    assert code == 0, err
    assert out.startswith(api.name) and "Tuners: 0 of 2 in use" in out
    assert "Watching now: nothing" in out, "this computer's admin sees what is watched"
    assert "News\\x1b[2J - recording" in out and "\x1b" not in out
    assert "and 2 more" in out
    code, out, _e = _run(api, "--json", "status")
    assert code == 0 and json.loads(out)["server"]["id"] == api.sid


def test_pair_new_makes_a_code_a_device_pairs_with(served):  # noqa: F811
    _home, api, _host, _s = served
    code, out, err = _run(api, "pair", "new", "--scope", "record")
    assert code == 0, err
    shown = out.splitlines()[0].split(": ", 1)[1]
    offer = api.pairing.live()
    assert offer is not None and offer.code == shown and offer.scopes == ("record", "control")
    assert "within 10 minutes" in out and api.identity.pin_text in out
    code, _o, err = _run(api, "pair", "new", "--kids")
    assert code == 2 and "--profile" in err and "Lisa" in err
    code, _o, err = _run(api, "pair", "new", "--kids", "--profile", "Nobody")
    assert code == 2 and "No kids profile is called Nobody" in err
    code, out, _e = _run(api, "pair", "new", "--kids", "--profile", "lisa")
    assert code == 0 and "the kids profile Lisa's" in out
    code, out, _e = _run(api, "--json", "pair", "new", "--scope", "admin", "--kids",
                         "--profile", "Lisa")
    made = json.loads(out)
    assert made["scopes"] == ["watch"] and made["kids"] is True and made["profile"] == "k1d5a0b1"
    assert api.pairing.live().profile == "k1d5a0b1"
    assert api.pairing.live().code == made["code"], "one code at a time: the new one"
    assert sp.raw_code(made["code"])


def _grid_of(lines):
    """A QR drawn in the terminal (half blocks, ANSI colours or none) back
    into its modules: True for a dark one, the quiet zone included."""
    import re

    from dopeiptv.core import qr
    plain = [re.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in lines]
    inverse = {v: k for k, v in qr.BLOCKS.items()}
    coloured = any("\x1b[" in ln for ln in lines)
    rows: list[list[bool]] = []
    for ln in plain:
        top, low = zip(*(inverse[c] for c in ln), strict=True)
        rows += [list(top), list(low)]
    if not coloured:                    # its light modules were drawn
        rows = [[not v for v in r] for r in rows]
    return rows


def _shown_qr(out):
    lines = out.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith("Or scan this"))
    return lines[i + 1:]


def test_pair_new_away_asks_for_reach_from_away_and_says_so(served, monkeypatch):  # noqa: F811
    _home, api, _host, _s = served
    monkeypatch.setattr(api, "away_offered", lambda: True)
    code, out, err = _run(api, "pair", "new", "--away")
    assert code == 0, err
    assert api.pairing.live().away is True
    assert "Reach from away turns on when the device pairs" in out
    code, out, _e = _run(api, "pair", "new")
    assert code == 0 and api.pairing.live().away is False and "Reach from away" not in out


@pytest.mark.parametrize(("no_color", "tty"), [("", True), ("1", True), ("", False)])
def test_pair_new_draws_the_qr_that_reads_back_to_its_parts(served, monkeypatch,  # noqa: F811
                                                            no_color, tty):
    """7.3: the QR in the terminal holds exactly the server id, its key's
    pin, the code shown above it and the home addresses the API answers on
    - drawn black on white where the terminal is told so (a tty, no
    NO_COLOR), else as its own light text (a file or a pipe too)."""
    from ipaddress import ip_interface

    from dopeiptv.core import home_net, qr
    _home, api, _host, _s = served
    monkeypatch.setattr(api, "bind", "0.0.0.0")
    monkeypatch.setattr(home_net, "own_addresses", lambda: [
        home_net.OwnAddress("lo", ip_interface("127.0.0.1/8")),
        home_net.OwnAddress("eth0", ip_interface("192.168.1.20/24")),
        home_net.OwnAddress("eth0", ip_interface("fe80::20/64")),
        home_net.OwnAddress("eth0", ip_interface("fd00::20/64")),
        home_net.OwnAddress("wan", ip_interface("203.0.113.5/24"))])
    monkeypatch.setenv("NO_COLOR", no_color)
    monkeypatch.setenv("TERM", "xterm")
    code, out, err = _run(api, "pair", "new", tty=tty)
    assert code == 0, err
    shown = out.splitlines()[0].split(": ", 1)[1]
    want = sp.qr_text(api.sid, api.identity.pin, shown,
                      [("192.168.1.20", api.port), ("fd00::20", api.port)])
    grid = _grid_of(_shown_qr(out))
    made = qr.encode(want, "M")
    n = made.size + 8
    assert [r[:n] for r in grid[:n]] == [[made.dark(x, y) for x in range(-4, made.size + 4)]
                                         for y in range(-4, made.size + 4)]
    got = sp.read_qr(want)
    assert got is not None and got.sid == api.sid and got.pin == api.identity.pin
    assert got.code == shown and got.addresses == (("192.168.1.20", api.port),
                                                   ("fd00::20", api.port))
    assert ("\x1b[" in out) is (tty and not no_color and os.name != "nt"), \
        "colours only on a terminal, never with NO_COLOR or in Windows' console"
    # The API's own answer has it too (8.4); --json prints it, nothing drawn.
    code, out, _e = _run(api, "--json", "pair", "new")
    made_json = json.loads(out)
    assert sp.read_qr(made_json["qr"]).code == made_json["code"]


def test_pair_new_says_why_there_is_no_qr(served):  # noqa: F811
    _home, api, _host, _s = served
    code, out, _e = _run(api, "pair", "new")
    assert code == 0 and "No QR:" in out and "Or scan" not in out, \
        "an API on loopback alone names no address a device could reach"
    code, out, _e = _run(api, "--json", "pair", "new")
    assert json.loads(out)["qr"] is None


def test_page_asks_y_or_n_for_each_browser_that_waits(served, monkeypatch):  # noqa: F811
    """``dopeiptvctl page``: each browser waiting to open the server's page,
    by its address and the code it shows, allowed on y alone - No by
    default and when nothing can be read; none waiting, the page's address
    and a wait for one."""
    home, api, _host, _s = served
    request, code = home.page_keys.ask("192.168.1.20")
    out, err = io.StringIO(), io.StringIO()
    rc = ctl.main(["page"], folder=api.folder, out=out, err=err, inp=io.StringIO("y\n"))
    assert rc == 0, err.getvalue()
    assert f"Allow the browser at 192.168.1.20 that shows {code}? [y/N]" in out.getvalue()
    assert "Allowed" in out.getvalue() and home.page_keys.wait(request)
    for answer in ("\n", "no\n", ""):
        request, code = home.page_keys.ask("192.168.1.20")
        out = io.StringIO()
        assert ctl.main(["page"], folder=api.folder, out=out, err=err,
                        inp=io.StringIO(answer)) == 0
        assert "Denied" in out.getvalue() and home.page_keys.wait(request) is None
    request, code = home.page_keys.ask("127.0.0.1")
    out = io.StringIO()
    ctl.main(["page"], folder=api.folder, out=out, err=err, inp=io.StringIO("y\n"))
    assert "localhost (127.0.0.1)" in out.getvalue()
    # None waiting: where the page is, then a wait for one - here cut short.
    monkeypatch.setattr(ctl, "PAGE_WAIT_S", 0.2)
    monkeypatch.setattr(ctl, "PAGE_LOOK_S", 0.05)
    out, err = io.StringIO(), io.StringIO()
    assert ctl.main(["page"], folder=api.folder, out=out, err=err, inp=io.StringIO("y\n")) == 1
    assert f"http://127.0.0.1:{home.port}/" in out.getvalue()
    assert "No browser asked within 2 minutes" in err.getvalue()
    code_, out_, _e = _run(api, "--json", "page")
    assert code_ == 0 and json.loads(out_)["items"] == []
    # An answer of another shape asks about nothing.
    assert ctl.page_requests({"items": [{"code": "x\x1b[2J", "from": "a"}, {"code": True}]}) == []
    assert ctl.page_addresses({"page": ["javascript:alert(1)", True]}) == []


def test_devices_are_listed_and_revoked(served):  # noqa: F811
    _home, api, _host, _s = served
    code, out, _e = _run(api, "devices")
    assert code == 0 and "No paired devices" in out
    token, did = _pair(api, "watch", name="Kitchen‮ TV")
    code, out, _e = _run(api, "devices")
    assert code == 0 and did in out and "Kitchen TV" in out and "watch" in out
    assert out.splitlines()[0].split()[:3] == ["ID", "NAME", "KIND"]
    assert token not in out
    code, out, _e = _run(api, "--json", "devices", "list")
    assert [d["id"] for d in json.loads(out)["items"]] == [did]
    code, out, _e = _run(api, "devices", "record", did, "on")
    assert code == 0 and "may record on the server" in out
    assert api.store.get(did).scopes == ("record",)
    assert _run(api, "devices", "record", did)[0] == 2
    code, out, _e = _run(api, "devices", "revoke", did)
    assert code == 0 and "Revoked" in out and api.store.get(did) is None
    code, _o, err = _run(api, "devices", "revoke", did)
    assert code == 1 and "said no (404)" in err
    code, _o, err = _run(api, "devices", "revoke", "../../etc")
    assert code == 2 and "by its ID" in err


def test_no_server_running_is_said(served, tmp_path):  # noqa: F811
    home, api, _host, _s = served
    e = io.StringIO()
    assert ctl.main(["status"], folder=str(tmp_path / "none"), out=io.StringIO(), err=e) == 2
    assert "does not run on this computer" in e.getvalue()
    folder = api.folder
    path = os.path.join(folder, sa.LOCAL_FILE)
    with open(path, encoding="utf-8") as f:
        kept = json.load(f)
    home.stop()
    kept["port"] = free_port()           # its own is another test's at once
    with open(path, "w", encoding="utf-8") as f:     # a credential a crash left behind
        json.dump(kept, f)
    os.chmod(path, 0o600)
    out, err2 = io.StringIO(), io.StringIO()
    assert ctl.main(["status"], folder=folder, out=out, err=err2) == 2
    assert "does not answer" in err2.getvalue()


def test_a_credential_that_does_not_read_is_said(served):  # noqa: F811
    _home, api, _host, _s = served
    path = os.path.join(api.folder, sa.LOCAL_FILE)
    good = json.loads(open(path, encoding="utf-8").read())
    for bad in (b"{", b"[]", json.dumps({**good, "port": 0}).encode(),
                json.dumps({**good, "token": "x"}).encode(),
                json.dumps({**good, "pin": "sha256/abc"}).encode(),
                json.dumps({**good, "server": "../x"}).encode(), b"\xff" * 10):
        server_identity.write_private(path, bad)
        code, _o, err = _run(api, "status")
        assert code == 2 and "does not read" in err, bad


def test_a_key_that_is_not_the_server_s_is_not_believed(served, tmp_path):  # noqa: F811
    _home, api, _host, _s = served
    other = server_identity.load(api.sid, str(tmp_path / "other"))
    server_identity.write_private(os.path.join(api.folder, server_identity.CERT_FILE),
                                  other.cert_pem.encode("ascii"))
    code, _o, err = _run(api, "status")
    assert code == 2 and "another certificate" in err


def test_it_speaks_to_this_computer_alone_and_takes_no_secret():
    """Rule 1 and rule 8: every connection it opens is to 127.0.0.1, and it
    has no option that takes a token, a code or a password."""
    tree = ast.parse((ROOT / "dopeiptv" / "ctl.py").read_text(encoding="utf-8"))
    hosts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else \
                getattr(node.func, "id", "")
            if name == "create_connection":
                hosts.append(node.args[0].elts[0].value)
            if name == "__init__" and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str) and "." in node.args[0].value:
                hosts.append(node.args[0].value)
    assert hosts and set(hosts) == {"127.0.0.1"}, hosts
    options = {a for act in ctl._parser()._actions for a in act.option_strings}
    for sub in ctl._parser()._subparsers._group_actions[0].choices.values():
        options |= {a for act in sub._actions for a in act.option_strings}
    assert not {o for o in options if any(w in o for w in ("token", "code", "password", "key"))}


def test_the_app_s_own_command_runs_it_without_a_window(tmp_path):
    assert ctl_arguments(["--ctl", "status"]) == ["status"]
    assert ctl_arguments(["status", "--ctl"]) is None
    assert ctl_arguments(["dopeiptv://play?x", "--ctl"]) is None
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    probe = ("import runpy, sys; sys.argv = ['dopeiptv.py', '--ctl', 'status']\n"
             "try:\n    runpy.run_path(%r, run_name='__main__')\n"
             "finally:\n    print('LOADED', [m for m in ('PyQt6.QtWidgets', 'PyQt6.QtGui', 'mpv', "
             "'cryptography') if m in sys.modules])\n") % str(ROOT / "dopeiptv.py")
    r = subprocess.run([sys.executable, "-c", probe], cwd=str(tmp_path), env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2, r.stderr
    assert "does not run on this computer" in r.stderr
    assert "LOADED []" in r.stdout, r.stdout
    if sys.platform != "win32":
        with pytest.raises(SystemExit):
            ctl.main(["--token", "x", "status"], folder=str(tmp_path))


def test_pair_new_gives_control_unless_told_not_and_devices_control_changes_it(served):  # noqa: F811
    _home, api, _host, _s = served
    code, out, err = _run(api, "pair", "new")
    assert code == 0, err
    assert api.pairing.live().scopes == ("watch", "control")
    assert "It may change the channel this computer's window plays" in out
    code, out, _e = _run(api, "pair", "new", "--no-control")
    assert code == 0 and api.pairing.live().scopes == ("watch",) and "change the channel" not in out
    dev, _t = api.store.add("TV", "apple-tv", ["watch"])
    code, out, err = _run(api, "devices", "control", dev.id, "on")
    assert code == 0 and "may change this computer's channel" in out, err
    assert api.store.get(dev.id).scopes == ("watch", "control")
    code, out, _e = _run(api, "devices", "control", dev.id, "off")
    assert code == 0 and api.store.get(dev.id).scopes == ("watch",) and "may not" in out
    code, _o, err = _run(api, "devices", "control", dev.id)
    assert code != 0 and "on or off" in err
