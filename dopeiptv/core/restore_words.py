"""What putting a backup back says, in the person's words, without a window:
the window's restore (ui/backup_dialogs.RestoreBackupDialog) and
``dopeiptv --restore`` on a terminal (dopeiptv/terminal.py) say the same.

What it holds (``holds``), what is left as it is here and why (``notes``),
each risky thing it would bring - a setting with its value, a switch that
lets others in with who, a playlist with its options (``risky_lines``, one
per core/backup.risky_choices name) - and why a file is not put back
(``refusal``); and the connection settings sync holds back, as its review
names them (``held_label``). Plain data in, words out: nothing here reads a
file or draws.
"""
from __future__ import annotations

from typing import Any

from ..i18n import tr

#: Each risky setting's words: the rows it has in Settings, joined by " · ".
RISKY_LABELS = {"nerd_rec_post": ("nerd_card_rec_after", "nerd_rec_post"),
                "nerd_mpv_options": ("nerd_mpv_options",),
                "nerd_mpv_config_dir": ("nerd_mpv_dir",),
                "nerd_shaders": ("nerd_card_player", "nerd_shaders"),
                "nerd_other_networks": ("nerd_card_lan",),
                "nerd_log_file": ("nerd_log_file",),
                "nerd_proxy": ("nerd_proxy",),
                "nerd_headers": ("nerd_headers",),
                "nerd_udpxy": ("nerd_card_udpxy",),
                "nerd_hooks_urls": ("nerd_card_hooks", "nerd_hooks_urls"),
                "nerd_hooks_header": ("nerd_card_hooks", "nerd_hooks_header"),
                "nerd_mqtt_host": ("nerd_card_mqtt", "nerd_mqtt_host"),
                "nerd_remote": ("nerd_remote",),
                "nerd_share": ("nerd_share",),
                "nerd_mqtt_commands": ("nerd_card_mqtt", "nerd_mqtt_commands"),
                "nerd_server": ("srv_run_card", "nerd_server"),
                "sync_code": ("sync_title", "sync_code"),
                "listenbrainz_token": ("restore_listenbrainz",),
                # A playlist's own options.
                "proxy": ("nerd_proxy",),
                "headers": ("nerd_headers",),
                "rewrite": ("nerd_src_rewrite",),
                "udpxy": ("nerd_card_udpxy",),
                "catchup_template": ("nerd_src_catchup",),
                "backup_servers": ("nerd_src_mirrors",),
                "nerd_dns_url": ("nerd_card_dns", "nerd_dns_url"),
                "dns_url": ("nerd_card_dns", "nerd_dns_url"),
                "cert_pin": ("cert_row",),
                "conn_limit": ("src_conn_limit",),
                "rec_more": ("src_rec_more",),
                "tls_unchecked": ("src_tls_unchecked",),
                "home_addresses": ("nerd_src_home",)}

#: What is shown as on, not with a value: the switches that let others in,
#: and the sync a backup joins this computer to (never its code).
SWITCHES = frozenset({"nerd_remote", "nerd_share", "nerd_mqtt_commands", "nerd_server",
                      "nerd_log_file", "sync_code", "trakt_access_token",
                      "simkl_access_token", "listenbrainz_token"})
#: A watch history signed in to: by the service's name.
SIGN_INS = {"trakt_access_token": "Trakt", "simkl_access_token": "Simkl"}
#: What a switch says beside itself for the setting that widens it.
WIDER = {"nerd_remote_lan": "nerd_remote_home", "nerd_server_adult": "srv_adult"}
#: What runs something on this computer: shown whole, up to WHOLE.
RUNS = frozenset({"nerd_rec_post", "nerd_mpv_options", "nerd_mpv_config_dir",
                  "nerd_shaders"})
WHOLE = 4000


#: A playlist's connection setting that sync holds back (core/sync.hold_back),
#: in the words of its row on a source's page - the sync review's, in the
#: window (ui/sync_review.py) and on a terminal (``dopeiptv --sync-review``).
HELD_LABELS = {"proxy": "nerd_proxy", "headers": "nerd_headers", "rewrite": "nerd_src_rewrite",
               "udpxy": "nerd_card_udpxy", "catchup_template": "nerd_src_catchup",
               "backup_servers": "nerd_src_mirrors", "dns_url": "nerd_card_dns",
               "cert_pin": "cert_row", "tls_unchecked": "src_tls_unchecked",
               "conn_limit": "src_conn_limit", "rec_more": "src_rec_more",
               "home_addresses": "nerd_src_home"}


def held_label(setting: str) -> str:
    """A setting sync holds back (its core/backup.RISKY_SOURCE name) in the
    app's words."""
    key = HELD_LABELS.get(setting)
    return tr(key) if key else setting


def label(key: str) -> str:
    """A risky setting, or a playlist's option, in the app's words."""
    if key in SIGN_INS:
        return tr("restore_signed_in", service=SIGN_INS[key])
    return " · ".join(tr(k) for k in RISKY_LABELS.get(key, (key,)))


def short(value: str, most: int = 90) -> str:
    """*value* on one line, cut at *most* characters."""
    value = " ".join(value.split())
    return value if len(value) <= most else value[:most - 1] + "…"


def risky_lines(risky: list, sources: list) -> list[str]:
    """The lines that name what *risky* (backup.risky()) and *sources*
    (backup.risky_sources()) set: a setting with its value, a switch that
    lets others in with who, a playlist with its options."""
    lines = []
    for key, value in risky:
        if key in SWITCHES:
            wider = WIDER.get(value)
            lines.append(label(key) + (" · " + tr(wider) if wider else ""))
        else:
            # What runs something is shown whole: a command cut at 90
            # characters hid whatever came after them.
            most = WHOLE if key in RUNS else 90
            lines.append(tr("backup_count", what=label(key), n=short(value, most)))
    for name, keys in sources:
        lines.append(tr("restore_risky_source", name=short(name, 40),
                        what=", ".join(label(k) for k in keys)))
    return lines


def holds(counts: dict[str, int]) -> list[str]:
    """What a backup holds, a line per kind it has (backup.summary()) - its
    sources always."""
    return [tr("backup_count", what=tr(f"backup_kind_{kind}"), n=n)
            for kind, n in counts.items() if n or kind == "sources"]


def notes(b: Any, missing: int, syncing: bool = False) -> list[str]:
    """What a restore of *b* over everything leaves as it is here and why:
    one it cannot replace, the files it has not, *missing* folder settings
    naming folders this computer has not, the remote's token, the logins a
    backup without a password left out, and (*syncing*) sync joining again."""
    from . import backup as bk
    replaceable = bk.replaceable(b)
    out = []
    if b.full and not replaceable:
        out.append(tr("restore_cannot_replace"))
    elif b.full and bk.kept(b):
        out.append(tr("restore_kept", what=", ".join(
            tr(f"backup_kind_{kind}") for kind in bk.kept(b))))
    if b.full and missing:
        out.append(tr("restore_missing_paths", n=missing))
    if b.full and bk.new_token_here(b):
        out.append(tr("restore_token_note"))
    if b.logins_out:
        out.append(tr("restore_no_logins"))
    if replaceable and syncing:
        out.append(tr("restore_sync_note"))
    return out


def refusal(reason: str, detail: str) -> str:
    """Why a file is not put back (core/backup.BackupError's reason and
    detail), in the person's words."""
    if reason == "unreadable":
        return tr("pl_import_unreadable", error=detail)
    if reason == "newer":
        return tr("restore_newer", version=detail or "?")
    return tr("restore_invalid")
