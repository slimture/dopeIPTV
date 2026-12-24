#!/usr/bin/env python3
"""A session cookie is not enough to change who can sign in (a review's
finding): inviting an admin, adding a passkey, removing the password or an
admin asks for the password (and code) or a passkey again, and holds for
that session alone, for admin_auth.CONFIRM_SECS; every admin's device is
told when an admin or a passkey is added; the session cookie is a
__Host- one; and the admin page's answers carry a policy of their own
without Stripe's sources.

Plain Python: ``python3 donate/test_admin_confirm.py`` runs them all
(pytest finds them too). Everything in a temporary directory, the service
on 127.0.0.1.
"""

from __future__ import annotations

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import test_admin_signin as T  # noqa: E402


def _signed_in(srv, donate, user: str = "pontus") -> str:
    status, _body, r = T._call(srv, "POST", "/admin/auth/password", {"user": user, "password": T.PASSWORD},
                               {"Origin": donate.ORIGIN})
    assert status == 200
    name = donate.SESSION_COOKIE + "="
    return [v.split(";")[0] for k, v in r.getheaders() if k == "Set-Cookie" and v.startswith(name)][0]


def test_a_cookie_alone_changes_nobody_who_can_sign_in():
    donate, _stats = T._donate()
    auth = T._admin(donate)
    T._admin(donate, "maria")
    told = []
    donate.push_ready = lambda: True
    donate.push = lambda title, body, url="", tag="": told.append((title, body, tag)) or (1, "")
    srv = T._serve(donate)
    try:
        cookie = _signed_in(srv, donate)
        site = {"Origin": donate.ORIGIN, "Cookie": cookie}

        def account(action: str, body=None, headers=None):
            return T._call(srv, "POST", "/admin/account/" + action, body or {}, headers or site)[:2]
        # Each change to who can sign in asks first - and changes nothing.
        for action, body in (("invite", {"user": "eve", "name": "Eve"}), ("passkey-options", {}),
                             ("passkey-add", {"credential": {}}), ("password-remove", {}),
                             ("remove", {"user": "maria"})):
            assert account(action, body) == (403, {"error": "Confirm it is you first.", "confirm": True}), action
        assert "maria" in auth._load()["users"] and auth._load()["users"]["pontus"]["password"]
        assert not auth._load()["invites"] and not told
        # What it asks for: the password here (no passkey yet).
        status, opts = account("confirm-options")
        assert status == 200 and opts == {"passkey": None, "password": True, "totp": False}
        # A wrong password confirms nothing, and counts as a failed sign-in.
        status, body = account("confirm", {"password": "not my password"})
        assert status == 400 and auth._fails
        assert account("invite", {"user": "eve", "name": "Eve"})[0] == 403
        # The right one: the changes go, for this session.
        assert account("confirm", {"password": T.PASSWORD})[0] == 200
        status, body = account("invite", {"user": "eve", "name": "Eve"})
        assert status == 200 and "invite=" in body["link"]
        for _ in range(50):
            if told:
                break
            time.sleep(0.05)
        assert told and told[0][0] == "An admin invite was made" and "pontus invited eve" in told[0][1]
        assert body["link"].split("invite=")[1] not in repr(told)          # never the token
        # Another session of the same admin is not confirmed by it.
        other = _signed_in(srv, donate)
        assert account("remove", {"user": "maria"}, {"Origin": donate.ORIGIN, "Cookie": other})[0] == 403
        # And a confirmation holds CONFIRM_SECS, then asks again.
        assert auth.CONFIRM_SECS <= 600
        for key in list(auth._confirmed):
            auth._confirmed[key] = int(time.time()) - 1
        assert account("remove", {"user": "maria"})[0] == 403
        # Taken up, the invite tells every device too.
        told.clear()
        token = body["link"].split("invite=")[1]
        assert T._call(srv, "POST", "/admin/auth/invite-password", {"token": token, "password": T.PASSWORD},
                       {"Origin": donate.ORIGIN})[0] == 200
        for _ in range(50):
            if told:
                break
            time.sleep(0.05)
        assert told and told[0][0] == "A new admin" and told[0][1].startswith("eve ")
    finally:
        srv.shutdown()
        sys.modules.pop("admin_auth", None)


def test_a_first_password_asks_who_it_is_too():
    # An admin with passkeys alone has no current password to show: with the
    # cookie alone a password could be set, and then everything confirmed by it.
    donate, _stats = T._donate()
    auth = T._admin(donate)
    srv = T._serve(donate)
    try:
        cookie = _signed_in(srv, donate)
        data = auth._load()
        data["users"]["pontus"].update(password="", passkeys=[{"id": "cGs", "key": {}, "label": "Key"}])
        auth._save(data)
        site = {"Origin": donate.ORIGIN, "Cookie": cookie}
        body = {"password": "a password of the thief's"}
        assert T._call(srv, "POST", "/admin/account/password", body, site)[:2] == (403, donate.CONFIRM_ASK)
        assert not auth._load()["users"]["pontus"]["password"]
        # Confirmed (their passkey): set. And a change of it asks for the current one, as before.
        auth.mark_confirmed(cookie.split("=", 1)[1])
        assert T._call(srv, "POST", "/admin/account/password", body, site)[0] == 200
        auth._confirmed.clear()
        assert T._call(srv, "POST", "/admin/account/password", {"password": T.PASSWORD}, site)[0] == 400
        assert T._call(srv, "POST", "/admin/account/password",
                       {"password": T.PASSWORD, "current": body["password"]}, site)[0] == 200
    finally:
        srv.shutdown()
        sys.modules.pop("admin_auth", None)


def test_the_account_tab_is_no_place_to_guess_either():
    # The current password and the authenticator's code, asked for by a change
    # on the Account tab, were tried without a limit and without being counted.
    donate, _stats = T._donate()
    auth = T._admin(donate)
    srv = T._serve(donate)
    try:
        cookie = _signed_in(srv, donate)
        site = {"Origin": donate.ORIGIN, "Cookie": cookie}
        data = auth._load()
        data["users"]["pontus"]["totp"] = {"secret": auth.totp_secret(), "last": 0}
        auth._save(data)
        now = "a new password of theirs"
        for action, body in (("password", {"password": now, "current": "a wrong password"}),
                             ("totp-remove", {"code": "12345x"})):
            auth._fails.clear()
            said = [T._call(srv, "POST", "/admin/account/" + action, body, site)[:2]
                    for _ in range(auth.FAIL_LIMIT + 1)]
            assert {s for s, _b in said} == {400}
            assert "Too many tries" not in said[-2][1]["error"] and "Too many tries" in said[-1][1]["error"], action
        auth._fails.clear()
        assert T._call(srv, "POST", "/admin/account/password", {"password": now, "current": T.PASSWORD}, site)[0] == 200
        assert not auth._fails
    finally:
        srv.shutdown()
        sys.modules.pop("admin_auth", None)


def test_the_admin_pages_policy_names_no_one_but_the_site():
    donate, _stats = T._donate()
    T._admin(donate)
    srv = T._serve(donate)
    try:
        cookie = _signed_in(srv, donate)
        for path, headers in (("/admin/", {"Cookie": cookie}), ("/admin/login", {}),
                              ("/admin/account", {"Cookie": cookie}), ("/admin/data", {})):
            _status, _body, r = T._call(srv, "GET", path, headers=headers)
            policy = r.getheader("Content-Security-Policy") or ""
            assert policy == donate.ADMIN_CSP, path
        for word in ("stripe", "https:", "*", "unsafe"):
            assert word not in donate.ADMIN_CSP
        assert "default-src 'self'" in donate.ADMIN_CSP and "frame-ancestors 'none'" in donate.ADMIN_CSP
        # The site's own answers are left to the site's policy (the tip dialog's Stripe).
        _status, _body, r = T._call(srv, "GET", "/pay/config")
        assert r.getheader("Content-Security-Policy") is None
    finally:
        srv.shutdown()
        sys.modules.pop("admin_auth", None)


def test_the_account_tab_asks_and_goes_on():
    with open(os.path.join(HERE, "admin", "account.js"), encoding="utf-8") as fh:
        js = fh.read()
    assert "err.body.confirm" in js and '"/admin/account/confirm-options"' in js
    assert 'P.post("/admin/account/confirm", { credential: cred })' in js
    assert 'input("password", "current-password"' in js and 'pw.value = ""' in js
    with open(os.path.join(HERE, "admin", "passkey.js"), encoding="utf-8") as fh:
        assert "err.body = j;" in fh.read()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
