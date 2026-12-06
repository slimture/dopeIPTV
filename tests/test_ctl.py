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

ROOT = Path(__file__).resolve().parent.parent


def _run(api, *argv):
    out, err = io.StringIO(), io.StringIO()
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
    assert offer is not None and offer.code == shown and offer.scopes == ("record",)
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
    kept = open(path, "rb").read()
    home.stop()
    with open(path, "wb") as f:          # a credential a crash left behind
        f.write(kept)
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
               QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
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
