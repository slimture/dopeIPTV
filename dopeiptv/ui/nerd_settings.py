"""Nerd in Settings: its own page, Status (the switch, what is in Nerd, how
it works), and while it is on five more under NERD - Network, Boxes and
lists, Player, Remote and automation, Diagnostics. Each setting that can be
tried has a line under it saying whether it works (ui/nerd_check_line.py,
core/nerd_check.py); each card says when its settings take effect.
core/nerd.py turns what is stored here into what the player and the network
do.

``build`` fills the page and returns ``commit(put)``, which open_settings
calls with its own put() like every other page's controls. Each of Nerd's
pages has a builder of its own (``_build_network``, ``_build_lists``,
``_build_player``, ``_build_serve``, ``_build_recordings`` - on Remote and
automation's page -, ``_build_diag``), handed what they share as a
``_Ctx``; each returns its values(), the keys it stores.
"""

from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ..core import nerd, nerd_check
from ..core.log import log, log_dir
from ..i18n import tr
from ..media.players import throwaway_mpv
from . import file_pick
from .nerd_check_line import CheckLine
from .widgets import mono_font
from .settings_ui import (
    Chip, ChipGroups, FlowLayout, SettingsPage, Stepper, ToggleSwitch, after_shown,
)

UA_CHOICES = [("", "nerd_ua_default"), ("vlc", "VLC"), ("kodi", "Kodi"), ("tivimate", "TiviMate"),
              ("smarters", "IPTV Smarters"), ("ffmpeg", "FFmpeg"), ("mag", "MAG box"),
              ("enigma2", "Enigma2"), ("chrome", "Chrome"), ("custom", "nerd_ua_custom")]
SPDIF_LABELS = [("ac3", "AC3"), ("eac3", "E-AC3"), ("dts", "DTS"), ("dts-hd", "DTS-HD"),
                ("truehd", "TrueHD")]
CACHE_CHOICES = [0, 64, 128, 256, 512, 1024, 2048]


class _FocusLeft(QObject):
    """Calls *fn* each time the widget it watches has lost the focus -
    after Qt has moved it on, so the widget no longer has it."""

    def __init__(self, widget: QWidget, fn: Callable[[], None]) -> None:
        super().__init__(widget)
        self._fn = fn
        widget.installEventFilter(self)

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - Qt's name
        if event.type() == QEvent.Type.FocusOut:
            QTimer.singleShot(0, self._fn)
        return False


def combo(items: list[tuple[str, str]], current: str) -> QComboBox:
    box = QComboBox()
    for value, label in items:
        box.addItem(tr(label) if label.startswith("nerd_") else label, value)
    i = box.findData(current)
    box.setCurrentIndex(i if i >= 0 else 0)
    box.setMaxVisibleItems(14)
    return box


def text_box(value: str, placeholder: str, lines: int = 4) -> QPlainTextEdit:
    """A few lines of typed text (headers, mpv options): monospaced, as a
    config file reads."""
    ed = QPlainTextEdit(value)
    ed.setPlaceholderText(placeholder)
    ed.setFont(mono_font())
    ed.setTabChangesFocus(True)
    ed.setFixedHeight(ed.fontMetrics().lineSpacing() * lines + 18)
    ed.setObjectName("NerdText")
    return ed


BOX_NAMES = {"enigma2": "Enigma2", "tvheadend": "Tvheadend", "hdhomerun": "HDHomeRun", "vdr": "VDR",
             "dvbviewer": "DVBViewer", "nextpvr": "NextPVR", "mythtv": "MythTV", "satip": "SAT>IP"}

#: Nerd's pages in the order its list shows them, and the settings on each
#: (what "2 changed" counts; boxes are counted as boxes).
PARTS = ("net", "boxes", "player", "serve", "diag")
PART_KEYS = {
    "net": ("nerd_user_agent", "nerd_referer", "nerd_headers", "nerd_proxy", "nerd_proxy_player",
            "nerd_ip_family", "nerd_net_timeout", "nerd_reconnect_max", "nerd_vpn_guard",
            "nerd_vpn_iface", "nerd_vpn_lan", "nerd_dns", "nerd_dns_url", "nerd_dns_fallback",
            "nerd_tls_strict"),
    "boxes": ("nerd_picon_dir", "nerd_picon_override", "nerd_udpxy", "nerd_failover", "nerd_numbers_keep"),
    "player": ("nerd_spdif", "nerd_video_sync", "nerd_interpolation", "nerd_probe", "nerd_demux_max_mb",
               "nerd_mpv_config_dir", "nerd_shaders", "nerd_mpv_options", "nerd_adelay_per_channel",
               "nerd_hls_quality", "nerd_hls_max_kbps", "nerd_low_latency", "nerd_rewind_player"),
    "serve": ("nerd_remote", "nerd_share", "nerd_remote_lan", "nerd_remote_port", "nerd_hooks",
              "nerd_hooks_urls", "nerd_mqtt", "nerd_mqtt_host", "nerd_mqtt_port", "nerd_mqtt_tls",
              "nerd_mqtt_client", "nerd_mqtt_prefix", "nerd_mqtt_ha", "nerd_mqtt_commands",
              "nerd_rec_template", "nerd_rec_post", "nerd_server_port",
              "nerd_server_tuners", "nerd_server_sources", "nerd_server_adult"),
    "diag": ("nerd_log_level", "nerd_log_file", "nerd_overlay_more", "nerd_health"),
}
#: Parts that share a page: the channel lists with the boxes, what follows a
#: recording with the rest of the automation.
PART_HOME = {"lists": "boxes", "rec": "serve"}


class _Defaults(nerd.Nerd):
    """Nerd's settings, noting the default each was read with: what an
    untouched page shows, so the list can say what was changed."""

    def __init__(self, settings: Any) -> None:
        super().__init__(settings)
        self.defaults: dict[str, str] = {}

    def get(self, key: str, default: str = "") -> str:
        self.defaults.setdefault(key, default)
        return super().get(key, default)


class _PartRow(QFrame):
    """One of Nerd's pages in its list: icon, name, what it is for, what is
    changed on it; a click (or Enter) opens it."""

    def __init__(self, page: SettingsPage, opened: Callable[[], None]) -> None:
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel

        from .settings_ui import page_icon
        from .theme import P
        super().__init__()
        self.setObjectName("NerdPart")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(page.title)
        self._opened = opened
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 8, 10, 8)
        h.setSpacing(12)
        icon = QLabel()
        if page.icon_kind and page.icon_base is not None:
            icon.setPixmap(page_icon(page.icon_kind, page.icon_base, 20, tint=P.get("nerd")).pixmap(20, 20))
        icon.setFixedWidth(22)
        h.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(page.title)
        name.setObjectName("NerdPartTitle")
        about = QLabel(page.subtitle)
        about.setObjectName("NerdPartAbout")
        about.setWordWrap(True)
        text.addWidget(name)
        text.addWidget(about)
        h.addLayout(text, 1)
        self.summary = QLabel("")
        self.summary.setObjectName("NerdPartSummary")
        h.addWidget(self.summary, 0, Qt.AlignmentFlag.AlignVCenter)
        arrow = QLabel("‹" if self.layoutDirection() == Qt.LayoutDirection.RightToLeft else "›")
        arrow.setObjectName("NerdPartArrow")
        h.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        for w in (icon, name, about, self.summary, arrow):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_summary(self, text: str, lit: bool) -> None:
        self.summary.setText(text)
        self.summary.setProperty("lit", lit)
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)

    def mouseReleaseEvent(self, event) -> None:       # noqa: N802 - Qt hook
        if self.rect().contains(event.position().toPoint()):
            self._opened()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:           # noqa: N802
        from PyQt6.QtCore import Qt
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._opened()
            return
        super().keyPressEvent(event)


@dataclass(eq=False)
class _Ctx:
    """What every page of Nerd's takes from ``build``: the stored values, the
    window, the pages, and the window's callbacks (build's docstring says
    what each does). One per Settings window."""

    n: _Defaults
    settings: Any
    parent: QWidget
    page: SettingsPage
    sub: dict[str, SettingsPage]
    source: Callable[[], dict | None] | None = None
    boxes: list[dict] | None = None
    edit: Callable[[str], None] | None = None
    add: Callable[[], None] | None = None
    channels: Callable[[], list[dict]] | None = None
    rec_dir: Callable[[], str] | None = None
    playlists: Callable[[], tuple[list[dict], str | None]] | None = None
    remote: Callable[[dict], dict] | None = None
    health_store: Callable[[], Any] | None = None
    numbers: Callable[[str, bool, Callable[[int], None]], None] | None = None
    in_use: Callable[[Callable[[list[tuple[str, str]]], None]], None] | None = None
    analysis: Callable[[], None] | None = None
    server: Callable[[], dict] | None = None
    #: Opens the running server's page, its browser then asked about
    #: (ui/mw_server.py); False while it does not run.
    server_open: Callable[[], bool] | None = None
    #: Shows a Settings page by its key (server mode's switch: Home server).
    open_page: Callable[[str], None] | None = None
    follow_link: Callable[..., bool] | None = None
    strm: Callable[[], None] | None = None
    #: Match channels to the guide… (ui/mw_box.py's _match_guide_channels).
    guide_match: Callable[[], None] | None = None
    #: Every check line made, started once Nerd is on and the window shows.
    lines: list[CheckLine] = field(default_factory=list)
    #: Matching picons may fetch channels from the provider.
    picons: CheckLine | None = None
    #: Nerd's switch, on Status (Remote and automation asks it).
    switch: Any = None

    def at(self, key: str) -> SettingsPage:
        """The page *key*'s part goes on: its own, the one it shares
        (PART_HOME), else Status."""
        return self.sub.get(key) or self.sub.get(PART_HOME.get(key, "")) or self.page

    def go(self, key: str, section: int = 0) -> None:
        """Leave search through the shell, or use the standalone page callback."""
        if self.follow_link is not None:
            self.follow_link(key, section=section)
        elif self.open_page is not None:
            self.open_page(key)

    def home_advanced(self) -> None:
        """Both VLANs and the way back from the server details lead here."""
        self.go("home_server", section=4)

    def val(self, key: str, default: str = "") -> str:
        return self.n.get(key, default)

    def check(self, job: Callable[[], Any], title: str, test: bool = False,
              test_text: str = "") -> CheckLine:
        line = CheckLine(job, title, test=test, test_text=test_text)
        self.lines.append(line)
        return line

    def src(self) -> dict | None:
        return self.source() if self.source is not None else None


@dataclass(eq=False)
class _Serve:
    """Remote and automation's part: what it stores, and the port it answers
    on now (None while all of it is off)."""

    values: Callable[[], dict[str, str]]
    on_port: Callable[[], int | None]
    #: follow(keys, again): the server's settings changed behind the page -
    #: the controls of those keys the person left alone show them (server
    #: card); *again* the page's own follow, for a field that waits for the
    #: focus to leave it. Returns the keys it left for the person's edit
    #: (the door being chosen there), followed after the next commit.
    follow: Callable[[set[str], Callable[[set[str]], None]], set[str] | None] | None = None
    #: door(out): what goes with what the page writes (*out*): the door as
    #: one - both its parts as shown - with its marks from what is stored
    #: now, never compared with what was shown; server mode on with no door
    #: stored, the door as shown.
    door: Callable[[dict[str, str]], dict[str, str]] | None = None
    #: written(done): what was stored of it: the card's door is that now.
    written: Callable[[dict[str, str]], None] | None = None


def build(page: SettingsPage, settings: Any, parent: QWidget,
          boxes: list[dict] | None = None,
          edit: Callable[[str], None] | None = None,
          add: Callable[[], None] | None = None,
          pages: dict[str, SettingsPage] | None = None,
          show_pages: Callable[[bool], None] | None = None,
          source: Callable[[], dict | None] | None = None,
          channels: Callable[[], list[dict]] | None = None,
          rec_dir: Callable[[], str] | None = None,
          playlists: Callable[[], tuple[list[dict], str | None]] | None = None,
          remote: Callable[[dict], dict] | None = None,
          open_page: Callable[[str], None] | None = None,
          health_store: Callable[[], Any] | None = None,
          numbers: Callable[[str, bool, Callable[[int], None]], None] | None = None,
          in_use: Callable[[Callable[[list[tuple[str, str]]], None]], None] | None = None,
          analysis: Callable[[], None] | None = None,
          server: Callable[[], dict] | None = None,
          server_open: Callable[[], bool] | None = None,
          strm: Callable[[], None] | None = None,
          guide_match: Callable[[], None] | None = None,
          follow_link: Callable[..., bool] | None = None,
          ) -> Callable[[Callable[[str, Any], None]], None]:
    """*page* is Nerd's own, Status: the switch, what is in Nerd, how it
    works. *pages* ("net", "boxes", "player", "serve", "diag") take the
    rest, shown by *show_pages* while Nerd is on; a part without a page of
    its own goes on the page it shares (PART_HOME), else on *page*.
    *boxes*: the box sources, each a click (*edit*, by id) from its options.
    *source*: the active source, which the network checks ask; *channels*:
    fetches its channel list, off the window's thread (the picon check
    matches against it). *remote*: puts the remote API and sharing as the
    page says now and returns how the server stands (its Test).
    *open_page*: shows a page by key (the list of Nerd's parts, their way
    back). *follow_link*: opens a specific tab, leaving search first.
    *health_store*: the window's stream health (core/health.py),
    whose worst channels the page lists and clears; without it, the one
    stored in *settings*. *numbers(action, keep, done)*: the active
    source's channel numbers - "count", "all" (number them in list order)
    or "clear"; *done* gets how many have one now (-1: the list could not
    be read). *in_use(fill)*: what is in use now - the account's
    connections and each box's tuners - handed to *fill* as lines while
    Diagnostics shows (ui/mw_connections.py). *analysis*: opens the stream analysis of what plays (Settings
    closes first, so the window sits beside the picture). *server*: how
    server mode stands now (ui/mw_server.py's state), for its line.
    *strm*: Export as .strm files… (ui/mw_strm.py). *guide_match*: the
    source in use's channels matched to the guide (ui/mw_box.py)."""
    n = _Defaults(settings)
    sub = pages or {}
    ctx = _Ctx(n=n, settings=settings, parent=parent, page=page, sub=sub, source=source,
               boxes=boxes, edit=edit, add=add, channels=channels, rec_dir=rec_dir,
               playlists=playlists, remote=remote, health_store=health_store,
               numbers=numbers, in_use=in_use, analysis=analysis, server=server,
               server_open=server_open, open_page=open_page, strm=strm,
               guide_match=guide_match, follow_link=follow_link)
    lines = ctx.lines

    # -- Nerd's own page: the switch, then how it works -------------------------
    c = page.card()
    switch = c.toggle(tr("nerd_switch"), n.on, tr("nerd_show_hint"))
    teaser = c.note(tr("nerd_teaser"))
    teaser_row = teaser.parentWidget()
    gated_from = len(page.cards)

    # -- what is in Nerd: its pages as a list that folds out under the switch ---
    parts_card = page.card(tr("nerd_card_parts")) if pages else None
    part_rows: list[tuple[str, _PartRow]] = []
    for key in PARTS:
        sp = sub.get(key)
        if sp is None or parts_card is None:
            continue
        row = _PartRow(sp, lambda p=sp: ctx.go(p.key, 1 if p.tabs is not None else 0))
        parts_card.widget(row, "")
        part_rows.append((key, row))
        sp.set_crumb(tr("nerd_page"), lambda: ctx.go(page.key))

    c = page.card(tr("nerd_card_how"))
    how = [("nerd_how_saved_t", "nerd_how_saved"), ("nerd_how_alone_t", "nerd_how_alone"),
           ("nerd_how_checks_t", "nerd_how_checks")]
    if pages:
        how.append(("nerd_how_pages_t", "nerd_how_pages"))
    c.widget(_how_block(how), " ".join(tr(t) + " " + tr(b) for t, b in how))
    ctx.switch = switch

    parts = (_build_network(ctx), _build_lists(ctx), _build_player(ctx))
    serve = _build_serve(ctx)
    parts += (serve.values, _build_recordings(ctx), _build_diag(ctx))

    def values() -> dict[str, str]:
        out = {"nerd_enabled": "true" if switch.isChecked() else "false"}
        for part in parts:
            out.update(part())
        return out
    # Off: the switch and what Nerd holds, nothing else. On: all of it - on
    # their own pages where there are pages, else gated here.
    first = page.cards[gated_from - 1]
    first.shown_if(teaser_row, lambda: not switch.isChecked())
    for card in page.cards[gated_from:]:
        for row, _text in card.rows:
            prev = card._shown_if.get(id(row))
            card.shown_if(row, lambda prev=prev: switch.isChecked() and (prev is None or prev()))

    def start_checks() -> None:
        for line in lines:
            if line is ctx.picons:
                after_shown(ctx.at("lists"), line.start)
            elif line.test_btn is None or getattr(line, "auto", False):
                line.start()

    def part_summary(key: str) -> tuple[str, bool]:
        if key == "boxes" and boxes:
            return tr("nerd_part_boxes", n=len(boxes)), True
        on = serve.on_port() if key == "serve" else None
        if on is not None:
            return tr("nerd_part_on", port=on), True
        now = values()
        changed = sum(1 for k in PART_KEYS.get(key, ()) if now.get(k, "") != n.defaults.get(k, ""))
        if changed:
            return tr("nerd_part_changed", n=changed), True
        return tr("nerd_part_no_boxes" if key == "boxes" else "nerd_part_untouched"), False

    def refresh_parts() -> None:
        for key, row in part_rows:
            row.set_summary(*part_summary(key))
    if part_rows:
        page.installEventFilter(_OnShow(page, refresh_parts))

    def unfold(card: QWidget) -> None:
        """The list opens downwards rather than appearing all at once."""
        from PyQt6.QtCore import QEasingCurve, QPropertyAnimation
        end = card.sizeHint().height()
        anim = QPropertyAnimation(card, b"maximumHeight", card)
        anim.setDuration(220)
        anim.setStartValue(0)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: card.setMaximumHeight(16777215) if not sip.isdeleted(card) else None)
        anim.start()

    def flip(on: bool) -> None:
        for card in page.cards:
            card.refresh()
        if show_pages is not None:
            show_pages(on)
        if on:
            start_checks()
            refresh_parts()
            if parts_card is not None and parts_card.isVisibleTo(page):
                unfold(parts_card)
    switch.toggled.connect(flip)
    if show_pages is not None:
        show_pages(n.on)
    if n.on:
        # Once the window is up, not while it is being built: their threads
        # took turns with the build, and each answer restyled its line
        # before the window had shown anything.
        after_shown(parent, start_checks)

    shown = values()
    refresh_parts()

    def commit(put: Callable[[str, Any], Any]) -> None:
        """Only what was changed here is written: a key whose control still
        says what the page showed - as it was built, or as last written -
        is left as it is stored, so an untouched window changes nothing and
        never writes back what changed behind it (a paired admin over the
        server's API, the window's own note or card). Only the server card
        follows such a change while the window is open (``follow``); every
        other key here shows it once Settings is opened again. A key *put*
        refuses (False: another profile's, the window built for one before)
        is still the page's to write. A change behind the page that was
        left for the person's own edit is followed once this has written -
        unless what it wrote covered it."""
        now = values()
        out = {k: v for k, v in now.items() if v != shown.get(k)}
        if out and serve.door is not None:
            out.update(serve.door(out))
        done: dict[str, str] = {}
        for key, value in out.items():
            if put(key, value) is False:
                continue
            done[key] = value
        if done and serve.written is not None:
            serve.written(done)
        fresh = values()
        for key in done:
            if key in fresh:
                shown[key] = fresh[key]
        left = skipped - set(done)
        skipped.clear()
        if left:
            follow(left)

    #: Keys changed behind the page while the person was changing them
    #: here: followed after the next commit, where it did not write them.
    skipped: set[str] = set()

    def follow(keys: set[str]) -> None:
        """(the window's thread) *keys* changed behind the page: the
        controls the person left alone show what is stored now, and that is
        what the page showed from then on; the rest wait for the next
        commit (``skipped``)."""
        now = values()
        alone = {k for k in keys if now.get(k) == shown.get(k)}
        skipped.update(set(keys) - alone)
        if not alone or serve.follow is None:
            return
        skipped.update(serve.follow(alone, follow) or set())
        after = values()
        for k in set(after) | set(shown):
            if now.get(k) == shown.get(k) and after.get(k) != now.get(k):
                # Moved by following, not by the person.
                if k in after:
                    shown[k] = after[k]
                else:
                    shown.pop(k, None)

    commit.lines = lines  # type: ignore[attr-defined]
    commit.follow = follow  # type: ignore[attr-defined]
    #: The switch: the link rows on other pages show only while it is on.
    commit.switch = switch  # type: ignore[attr-defined]
    return commit


def _build_network(ctx: _Ctx) -> Callable[[], dict[str, str]]:
    """Network: who the app says it is, the proxy, the connection, own DNS,
    the VPN guard and a way to the other networks (VLANs), Settings > Home
    server's. Returns its values()."""
    n, at, val, check, src, lines = ctx.n, ctx.at, ctx.val, ctx.check, ctx.src, ctx.lines
    if "net" in ctx.sub:
        at("net").sections([tr("nerd_tab_net"), tr("nerd_card_conn"),
                            "VPN · " + tr("nerd_ck_title_lan")])
    # -- network: who the app says it is -------------------------------------------
    c = at("net").card(tr("nerd_card_identity"), section=2)
    c.note(tr("nerd_identity_intro"))
    ua_stored = val("nerd_user_agent")
    ua_key = ua_stored if ua_stored in nerd.UA_PRESETS or not ua_stored else "custom"
    ua_box = combo(UA_CHOICES, ua_key)
    agent = c.row(tr("nerd_user_agent"), ua_box, tr("nerd_user_agent_hint"), search="user-agent UA")
    ua_custom = QLineEdit(ua_stored if ua_key == "custom" else "")
    ua_custom.setPlaceholderText("MyPlayer/1.0")
    ua_row = c.row(tr("nerd_ua_custom"), ua_custom)
    c.dependent_rows(agent, [ua_row], lambda: ua_box.currentData() == "custom", ua_box.currentIndexChanged)
    referer = QLineEdit(val("nerd_referer"))
    referer.setPlaceholderText("https://portal.example.com/")
    c.row("Referer", referer, tr("nerd_referer_hint"))
    headers = text_box(val("nerd_headers"), "X-Forwarded-For: 203.0.113.7\nOrigin: https://example.com", 3)

    def ua_now() -> str:
        key = ua_box.currentData()
        if key == "custom":
            return ua_custom.text().strip() or nerd.DEFAULT_UA
        return nerd.UA_PRESETS.get(key, "") or nerd.DEFAULT_UA

    def hdrs_now() -> dict[str, str]:
        out = nerd.parse_headers(headers.toPlainText())
        if referer.text().strip():
            out["Referer"] = referer.text().strip()
        return out

    def proxy_now() -> str:
        return proxy.text().strip()

    def identity_job() -> Any:
        s = src()
        url = nerd_check.probe_url(s)
        ua, h, px = ua_now(), hdrs_now(), proxy_now()
        if url is None:
            return lambda: nerd_check.Check(nerd_check.INFO, "nerd_ck_no_source")
        return lambda: nerd_check.check_request(url, ua, h, px, secrets=nerd_check.source_secrets(s))
    id_line = check(identity_job, tr("nerd_ck_title_identity"), test=True,
                    test_text=tr("nerd_ck_test_source"))
    c.row(tr("nerd_headers"), headers, tr("nerd_headers_hint"), stretch_control=True,
          search="HTTP header", below=id_line)
    c.note(tr("nerd_applies_stream"))

    # -- network: the proxy ------------------------------------------------------------
    c = at("net").card(tr("nerd_card_proxy"), section=1)
    proxy = QLineEdit(val("nerd_proxy"))
    proxy.setPlaceholderText("http://192.168.1.1:3128")

    def proxy_job() -> Any:
        px = proxy_now()
        if not px:
            return None
        s = src()
        url = nerd_check.probe_url(s)
        ua, h = ua_now(), hdrs_now()
        if url is None:
            return lambda: nerd_check.check_proxy_listens(px)
        return lambda: nerd_check.check_request(url, ua, h, px, about_proxy=True,
                                                secrets=nerd_check.source_secrets(s))
    px_line = check(proxy_job, tr("nerd_ck_title_proxy"), test=True)
    proxy_row = c.row(tr("nerd_proxy"), proxy, tr("nerd_proxy_hint"), search="proxy HTTP", below=px_line)
    proxy_player = c.toggle(tr("nerd_proxy_player"), n.flag("nerd_proxy_player", True))
    c.dependent_rows(proxy_row, [c.rows[-1][0]], lambda: bool(proxy_now()), proxy.textChanged)
    c.note(tr("nerd_applies_stream"))

    # -- network: the connection ---------------------------------------------------------
    c = at("net").card(tr("nerd_card_conn"), section=2)
    ip_box = combo([("auto", "nerd_ip_auto"), ("ipv4", "nerd_ip_v4"), ("ipv6", "nerd_ip_v6")],
                   val("nerd_ip_family", "auto"))

    def ip_job() -> Any:
        url = nerd_check.probe_url(src())
        fam = ip_box.currentData()
        if url is None:
            return lambda: nerd_check.Check(nerd_check.INFO, "nerd_ck_no_source")
        return lambda: nerd_check.check_ip_family(url, fam)
    ip_line = check(ip_job, tr("nerd_ck_title_ip"), test=True)
    c.row(tr("nerd_ip_family"), ip_box, tr("nerd_ip_family_hint"), search="IPv4 IPv6", below=ip_line)
    timeout = Stepper(lo=5, hi=180, value=n.num("nerd_net_timeout", 30) or 30, width=130)
    c.row(tr("nerd_timeout"), timeout, tr("nerd_timeout_hint"))
    recon = Stepper(lo=1, hi=60, value=n.num("nerd_reconnect_max", 5) or 5, width=130)
    c.row(tr("nerd_reconnect"), recon, tr("nerd_reconnect_hint"))
    # The player's and the recorder's certificate check for a server at
    # home too (core/nerd.py, STRICT_TLS): every internet stream's is
    # checked already (checks_certificate); off by default - a box's or a
    # media server's certificate is often its own.
    tls_strict = c.toggle(tr("nerd_tls_strict"), n.flag("nerd_tls_strict"), tr("nerd_tls_strict_hint"))
    c.note(tr("nerd_applies_conn"))

    # -- network: own DNS (ui/net_advanced.py) ----------------------------------------------
    from . import net_advanced
    dns_values = net_advanced.dns_card(at("net"), n, lines, src, proxy_now)

    # -- network: the VPN guard ------------------------------------------------------------
    c = at("net").card(tr("nerd_card_vpn"), section=3)
    guard = c.toggle(tr("nerd_vpn_guard"), n.flag("nerd_vpn_guard"), tr("nerd_vpn_guard_hint"))
    guard_row = c.rows[-1][0]
    iface = QLineEdit(val("nerd_vpn_iface"))
    iface.setPlaceholderText(tr("nerd_vpn_iface_auto"))
    iface_row = c.row(tr("nerd_vpn_iface"), iface, tr("nerd_vpn_iface_hint"), search="WireGuard wg0 tun0 VPN")
    vpn_lan = c.toggle(tr("nerd_vpn_lan"), n.flag("nerd_vpn_lan"))
    lan_row = c.rows[-1][0]
    c.dependent_rows(guard_row, [iface_row, lan_row], guard.isChecked, guard.toggled)

    def vpn_job() -> Any:
        name = iface.text().strip()
        return lambda: nerd_check.check_vpn(name)
    vpn_line = check(vpn_job, tr("nerd_ck_title_vpn"), test=True, test_text=tr("nerd_vpn_check"))
    c.widget(vpn_line, "VPN WireGuard")
    vpn_line.auto = True
    c.note(tr("nerd_applies_vpn"))

    # -- network: the other networks (VLANs) are Settings > Home server's (one
    # setting, one place, Nerd on or off): a way to them here.
    lan = at("net").card(tr("nerd_card_lan"), section=3)
    lan.link(tr("nerd_card_lan"), tr("nerd_lan_moved"), tr("hs_title"),
             ctx.home_advanced,
             search="VLAN subnet other network IoT guest router mDNS Bonjour SSDP Chromecast "
                    "DLNA Kodi")

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        ua = ua_box.currentData()
        put("nerd_user_agent", ua_custom.text().strip() if ua == "custom" else ua)
        put("nerd_referer", referer.text().strip())
        put("nerd_headers", headers.toPlainText().strip())
        put("nerd_proxy", proxy.text().strip())
        put("nerd_proxy_player", "true" if proxy_player.isChecked() else "false")
        put("nerd_ip_family", ip_box.currentData())
        put("nerd_net_timeout", str(timeout.value()))
        put("nerd_reconnect_max", str(recon.value()))
        put("nerd_tls_strict", "true" if tls_strict.isChecked() else "false")
        put("nerd_vpn_guard", "true" if guard.isChecked() else "false")
        put("nerd_vpn_iface", iface.text().strip())
        put("nerd_vpn_lan", "true" if vpn_lan.isChecked() else "false")
        out.update(dns_values())
        return out
    return values


def _build_lists(ctx: _Ctx) -> Callable[[], dict[str, str]]:
    """Boxes and lists: the box sources, picons, udpxy, failover, the guide
    and channel numbers of the user's own. Returns its values()."""
    n, at, val, check, src, parent = ctx.n, ctx.at, ctx.val, ctx.check, ctx.src, ctx.parent
    boxes, edit, add, channels = ctx.boxes, ctx.edit, ctx.add, ctx.channels
    playlists, numbers = ctx.playlists, ctx.numbers
    if "boxes" in ctx.sub:
        at("boxes").sections([tr("nerd_card_boxes"), tr("fav_channels"), tr("src_tab_streams")])
    # -- boxes and servers ---------------------------------------------------------------
    if boxes is not None or "boxes" in ctx.sub:
        c = at("boxes").card(tr("nerd_card_boxes"), section=1)
        c.note(tr("nerd_boxes_intro"))
        for pl in boxes or []:
            btn = QPushButton(tr("nerd_box_options"))
            btn.clicked.connect(lambda _c=False, pid=pl.get("id"): edit and pid and edit(pid))
            c.row(str(pl.get("name") or pl.get("server") or ""), btn,
                  f"{BOX_NAMES.get(pl.get('kind') or '', '')} · {pl.get('server') or ''}",
                  search="box Enigma2 Tvheadend HDHomeRun VDR DVBViewer NextPVR MythTV SAT>IP")
        if not boxes:
            c.note(tr("nerd_no_boxes"))
        if add is not None:
            add_btn = QPushButton(tr("nerd_add_box"))
            add_btn.clicked.connect(lambda _c=False: add())
            c.layout_row(_hbox(add_btn), "box Enigma2 Tvheadend HDHomeRun VDR DVBViewer NextPVR MythTV SAT>IP add")

    # -- channels: picons ------------------------------------------------------------------
    c = at("lists").card(tr("nerd_card_picons"), section=2)
    picon_dir = QLineEdit(val("nerd_picon_dir"))
    picon_dir.setPlaceholderText("~/picons")
    pick_picons = QPushButton(tr("nerd_choose"))

    def choose_picons() -> None:
        d = file_pick.folder(parent, tr("nerd_picon_dir"), picon_dir.text() or "")
        if d:
            picon_dir.setText(d)
            picon_dir.editingFinished.emit()
    pick_picons.clicked.connect(choose_picons)
    picon_row = QHBoxLayout()
    picon_row.setSpacing(8)
    picon_row.addWidget(picon_dir, 1)
    picon_row.addWidget(pick_picons)

    def picon_job() -> Any:
        folder = picon_dir.text().strip()
        if not folder:
            return None
        fetch = channels

        def run() -> Any:
            try:
                rows = list(fetch() or []) if fetch is not None else []
            except Exception as e:      # no list now: count the picons alone
                log.info("nerd check: no channel list for picons: %s", e)
                rows = []
            return nerd_check.check_picons(folder, rows)
        return run
    pi_line = check(picon_job, tr("nerd_ck_title_picons"))
    ctx.picons = pi_line
    picon_dir.textChanged.connect(pi_line.changed)
    c.row(tr("nerd_picon_dir"), picon_row, tr("nerd_picon_dir_hint"), stretch_control=True,
          search="picon logo SNP", below=pi_line)
    picon_over = c.toggle(tr("nerd_picon_override"), n.flag("nerd_picon_override"))
    c.note(tr("nerd_applies_reload"))

    # -- channels: multicast ---------------------------------------------------------------
    c = at("lists").card(tr("nerd_card_udpxy"), section=3)
    udpxy = QLineEdit(val("nerd_udpxy"))
    udpxy.setPlaceholderText("http://192.168.1.1:4022")

    def udpxy_job() -> Any:
        url = udpxy.text().strip()
        return (lambda: nerd_check.check_udpxy(url)) if url else None
    ux_line = check(udpxy_job, tr("nerd_ck_title_udpxy"), test=True)
    c.row("udpxy", udpxy, tr("nerd_udpxy_hint"), search="multicast udp rtp IPTV", below=ux_line)
    c.note(tr("nerd_applies_reload"))

    # -- channels: failover ----------------------------------------------------------------
    from ..services import failover
    c = at("lists").card(tr("nerd_card_failover"), section=3)
    fail_on = ToggleSwitch(n.flag("nerd_failover"))
    fail_on.setAccessibleName(tr("nerd_failover"))

    def failover_job() -> Any:
        pls, active = playlists() if playlists is not None else ([], None)
        return lambda: failover.check_sources(pls, active)
    fo_line = check(failover_job, tr("nerd_ck_title_failover"))
    c.row(tr("nerd_failover"), fail_on, tr("nerd_failover_hint"),
          search="failover backup another source fallback", below=fo_line)
    c.note(tr("nerd_applies_stream"))

    # -- channels: guide -------------------------------------------------------------------
    c = at("lists").card(tr("nerd_card_guide"), section=2)
    c.note(tr("nerd_epg_multi"))
    c.note(tr("nerd_epg_map_note"))
    if ctx.guide_match is not None:
        match = ctx.guide_match
        match_btn = QPushButton(tr("gm_menu"))
        match_btn.clicked.connect(lambda _c=False: match())
        c.row(tr("gm_title"), match_btn, tr("gm_row_hint"),
              search="guide channel match tvg-id epg mapping automatic xmltv schedules direct")

    # -- films and series for a media server: .strm files ------------------------------------
    if ctx.strm is not None:
        strm = ctx.strm
        c = at("lists").card(tr("nerd_card_strm"), section=1)
        strm_btn = QPushButton(tr("strm_export_btn"))
        strm_btn.clicked.connect(lambda _c=False: strm())
        c.row(tr("strm_export_row"), strm_btn, tr("strm_note"),
              search="strm Jellyfin Emby Kodi Plex library export movies series films files")

    # -- channels: numbers of the user's own ------------------------------------------------
    c = at("lists").card(tr("nerd_card_chno"), section=2)
    c.note(tr("nerd_chno_intro"))
    chno_keep = c.toggle(tr("nerd_chno_keep"), n.flag("nerd_numbers_keep", True), tr("nerd_chno_keep_hint"))
    chno_all = QPushButton(tr("nerd_chno_all_btn"))
    chno_clear = QPushButton(tr("nerd_chno_clear_btn"), objectName="Danger")
    # How many the active source has, under the button that changes it.
    chno_state = QLabel("")
    chno_state.setObjectName("SettingsHint")
    chno_state.setWordWrap(True)
    chno_state.setStyleSheet("font-size:12px;")
    c.row(tr("nerd_chno_all"), chno_all, tr("nerd_chno_all_hint"),
          search="channel number numbers LCN zap renumber order", below=chno_state)
    c.row(tr("nerd_chno_clear"), chno_clear, tr("nerd_chno_clear_hint"),
          search="channel number numbers reset")

    def chno_source() -> str:
        s = src() or {}
        return str(s.get("name") or s.get("server") or "") if s.get("id") else ""

    def chno_said(count: int) -> None:
        if sip.isdeleted(chno_state):
            return
        name = chno_source()
        for b in (chno_all, chno_clear):
            b.setEnabled(bool(name) and numbers is not None)
        if not name:
            chno_state.setText(tr("nerd_chno_no_source"))
        elif count < 0:
            chno_state.setText(tr("nerd_chno_failed"))
        elif count == 0:
            chno_state.setText(tr("nerd_chno_none", source=name))
        else:
            chno_state.setText(tr("nerd_chno_count", source=name, n=count))

    def chno_number_all() -> None:
        if numbers is None:
            return
        chno_all.setEnabled(False)
        chno_state.setText(tr("nerd_chno_working"))
        numbers("all", chno_keep.isChecked(), chno_said)

    def chno_clear_all() -> None:
        from .message_box import confirm
        if numbers is None or not confirm(parent, tr("nerd_chno_clear"),
                                          tr("nerd_chno_clear_ask", source=chno_source()),
                                          default_yes=False, danger=True):
            return
        numbers("clear", False, chno_said)
    chno_all.clicked.connect(lambda _c=False: chno_number_all())
    chno_clear.clicked.connect(lambda _c=False: chno_clear_all())
    if numbers is not None:
        numbers("count", False, chno_said)
    else:
        chno_said(0)

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        put("nerd_picon_dir", picon_dir.text().strip())
        put("nerd_picon_override", "true" if picon_over.isChecked() else "false")
        put("nerd_udpxy", udpxy.text().strip())
        put("nerd_failover", "true" if fail_on.isChecked() else "false")
        put("nerd_numbers_keep", "true" if chno_keep.isChecked() else "false")
        return out
    return values


def _build_player(ctx: _Ctx) -> Callable[[], dict[str, str]]:
    """Player: picture and sound, channel start and buffer, low latency,
    adaptive streams and mpv itself. Returns its values()."""
    n, at, val, check, lines, parent = ctx.n, ctx.at, ctx.val, ctx.check, ctx.lines, ctx.parent
    from . import net_advanced
    if "player" in ctx.sub:
        at("player").sections([tr("set_card_stream_buffer"), tr("nerd_card_player"), tr("nerd_card_mpv")])
    # -- the player: picture and sound -------------------------------------------------------
    c = at("player").card(tr("nerd_card_player"), section=2)
    spdif_on = set(val("nerd_spdif").split(","))
    spdif = [Chip(label, key in spdif_on) for key, label in SPDIF_LABELS]
    c.row(tr("nerd_spdif"), ChipGroups([("", spdif)]), tr("nerd_spdif_hint"), stretch_control=True,
          search="passthrough S/PDIF HDMI receiver AC3 DTS TrueHD")
    sync = combo([("", "nerd_sync_audio"), ("display-resample", "nerd_sync_resample"),
                  ("display-vdrop", "nerd_sync_vdrop")], val("nerd_video_sync"))
    c.row(tr("nerd_sync"), sync, tr("nerd_sync_hint"), search="video-sync display-resample")

    def picture_pairs() -> list[tuple[str, str]]:
        out = []
        codecs = [k for (k, _l), chip in zip(SPDIF_LABELS, spdif, strict=True) if chip.isChecked()]
        if codecs:
            out.append(("audio-spdif", ",".join(codecs)))
        if sync.currentData():
            out.append(("video-sync", sync.currentData()))
        if interp.isChecked():
            out += [("interpolation", "yes"), ("tscale", "oversample")]
        return out

    def picture_job() -> Any:
        pairs = picture_pairs()
        return (lambda: nerd_check.check_mpv_options("", extra=pairs, make_mpv=throwaway_mpv)) if pairs else None
    pic_line = check(picture_job, tr("nerd_ck_title_mpv"))
    interp = ToggleSwitch(n.flag("nerd_interpolation"))
    interp.setAccessibleName(tr("nerd_interpolation"))
    c.row(tr("nerd_interpolation"), interp, tr("nerd_interpolation_hint"), below=pic_line)
    for chip in spdif:
        chip.toggled.connect(pic_line.changed)
    sync.currentIndexChanged.connect(pic_line.changed)
    interp.toggled.connect(pic_line.changed)
    c.note(tr("nerd_applies_now"))
    # How the picture is drawn (media/video_thread.py, core/video_mode.py):
    # this copy's default until the person chooses, then theirs whether
    # Nerd is on or not - a way out that stays taken. Read as the player is
    # made; Diagnostics shows which way it draws now.
    from ..core import video_mode
    chose = video_mode.choice(ctx.settings)
    own_thread = ToggleSwitch(chose == "on" if chose else video_mode.default_on_here())
    own_thread.setAccessibleName(tr("setting_video_thread"))
    c.row(tr("setting_video_thread"), own_thread, tr("setting_video_thread_hint"),
          search="video thread drawing render OpenGL troubleshoot")
    # The screen's refresh rate following the video while it fills the
    # screen (core/refresh_rate.py, ui/mw_refresh.py): off by default.
    from ..core import refresh_rate
    refresh_box = c.toggle(tr("nerd_refresh_match"), n.flag(refresh_rate.SETTING),
                           tr("nerd_refresh_match_hint"))

    # -- the player: channel start and buffer --------------------------------------------------
    c = at("player").card(tr("nerd_card_start"), section=1)
    probe = combo([("instant", "nerd_probe_instant"), ("", "nerd_probe_fast"),
                   ("thorough", "nerd_probe_thorough")], val("nerd_probe"))
    c.row(tr("nerd_probe"), probe, tr("nerd_probe_hint"))
    cache = combo([(str(mb), tr("nerd_cache_auto") if not mb else f"{mb} MB") for mb in CACHE_CHOICES],
                  str(n.num("nerd_demux_max_mb", 0)))
    c.row(tr("nerd_cache"), cache, tr("nerd_cache_hint"), search="demuxer-max-bytes")
    adelay = c.toggle(tr("nerd_adelay"), n.flag("nerd_adelay_per_channel", True), tr("nerd_adelay_hint"))
    # The way back to the player's own memory for rewinding live channels
    # (core/local_buffer.own_buffer): dopeIPTV's own buffer on disk is
    # everyone's, this is for a provider whose streams it does not suit.
    from ..core import local_buffer
    rewind_player = c.toggle(tr("nerd_rewind_player"), n.flag(local_buffer.PLAYER_KEY),
                             tr("nerd_rewind_player_hint"))
    c.note(tr("nerd_applies_stream"))

    # -- the player: low latency for live (ui/net_advanced.py) ------------------------------------
    latency_values = net_advanced.latency_card(at("player"), n, lines, throwaway_mpv)

    # -- the player: adaptive streams (HLS) ------------------------------------------------------
    from ..core import hls_cap
    c = at("player").card(tr("nerd_card_hls"), section=1)
    hls_q = combo([("", "nerd_hls_best"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"),
                   ("lowest", "nerd_hls_lowest")], val("nerd_hls_quality"))
    hls_spin = QSpinBox()
    hls_spin.setRange(0, 200000)
    hls_spin.setSingleStep(500)
    hls_spin.setSuffix(" kbit/s")
    hls_spin.setSpecialValueText(tr("nerd_hls_no_limit"))
    hls_spin.setValue(max(0, n.num("nerd_hls_max_kbps", 0)))
    hls_spin.setAccessibleName(tr("nerd_hls_max_rate"))
    hls_rate = Stepper(hls_spin, width=170)

    def hls_job() -> Any:
        cap = hls_cap.cap_of(hls_q.currentData(), hls_spin.value())
        return (lambda: hls_cap.check(cap, make_mpv=throwaway_mpv)) if cap.active else None
    hls_line = check(hls_job, tr("nerd_ck_title_hls"))
    quality = c.row(tr("nerd_hls_quality"), hls_q, tr("nerd_hls_quality_hint"),
                    search="HLS adaptive quality resolution 1080p 720p 480p variant hls-bitrate", below=hls_line)
    rate_row = c.row(tr("nerd_hls_max_rate"), hls_rate, tr("nerd_hls_max_rate_hint"),
                     search="HLS bitrate kbit hls-bitrate bandwidth")
    c.dependent_rows(quality, [rate_row], lambda: hls_q.currentData() != "lowest", hls_q.currentIndexChanged)
    hls_q.currentIndexChanged.connect(hls_line.changed)
    hls_spin.valueChanged.connect(hls_line.changed)
    c.note(tr("nerd_applies_stream"))

    # -- the player: mpv itself ----------------------------------------------------------------
    c = at("player").card(tr("nerd_card_mpv"), section=3)
    conf_dir = QLineEdit(val("nerd_mpv_config_dir"))
    conf_dir.setPlaceholderText("~/.config/mpv")
    pick_dir = QPushButton(tr("nerd_choose"))

    def choose_dir() -> None:
        d = file_pick.folder(parent, tr("nerd_mpv_dir"), conf_dir.text() or "")
        if d:
            conf_dir.setText(d)
            conf_dir.editingFinished.emit()
    pick_dir.clicked.connect(choose_dir)
    dir_row = QHBoxLayout()
    dir_row.setSpacing(8)
    dir_row.addWidget(conf_dir, 1)
    dir_row.addWidget(pick_dir)

    def dir_job() -> Any:
        folder = conf_dir.text().strip()
        return (lambda: nerd_check.check_mpv_dir(folder)) if folder else None
    dir_line = check(dir_job, tr("nerd_ck_title_mpvdir"))
    conf_dir.textChanged.connect(dir_line.changed)
    c.row(tr("nerd_mpv_dir"), dir_row, tr("nerd_mpv_dir_hint"), stretch_control=True,
          search="mpv.conf scripts lua", below=dir_line)
    shaders = text_box(val("nerd_shaders"), "~/.config/mpv/shaders/FSRCNNX_x2_8-0-4-1.glsl", 2)
    add_shader = QPushButton(tr("nerd_add_shader"))

    def pick_shader() -> None:
        files = file_pick.open_files(parent, tr("nerd_shaders"), "",
                                     "GLSL (*.glsl *.hook);;*")
        if files:
            have = shaders.toPlainText().strip()
            shaders.setPlainText("\n".join(x for x in [have, *files] if x))
    add_shader.clicked.connect(pick_shader)
    shader_col = QVBoxLayout()
    shader_col.setSpacing(6)
    shader_col.addWidget(shaders)
    shader_col.addLayout(_hbox(add_shader))

    def shader_job() -> Any:
        text = shaders.toPlainText()
        return (lambda: nerd_check.check_shaders(text)) if text.strip() else None
    sh_line = check(shader_job, tr("nerd_ck_title_shaders"))
    shaders.textChanged.connect(sh_line.changed)
    c.row(tr("nerd_shaders"), shader_col, tr("nerd_shaders_hint"), stretch_control=True,
          search="glsl FSRCNNX Anime4K upscaling", below=sh_line)
    raw = text_box(val("nerd_mpv_options"), "deband=yes\nscale=ewa_lanczossharp\nvolume-max=150", 6)

    def raw_job() -> Any:
        text = raw.toPlainText()
        return (lambda: nerd_check.check_mpv_options(text, make_mpv=throwaway_mpv)) if text.strip() else None
    raw_line = check(raw_job, tr("nerd_ck_title_mpv"))
    raw.textChanged.connect(raw_line.changed)
    c.row(tr("nerd_mpv_options"), raw, tr("nerd_mpv_options_hint"), stretch_control=True,
          search="mpv.conf options", below=raw_line)
    c.note(tr("nerd_applies_mpv"))

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        put("nerd_spdif", ",".join(k for (k, _l), chip in zip(SPDIF_LABELS, spdif, strict=True) if chip.isChecked()))
        put("nerd_video_sync", sync.currentData())
        put("nerd_interpolation", "true" if interp.isChecked() else "false")
        # Stored once chosen (commit writes a key nobody stored only when it
        # differs from what the page showed).
        put(video_mode.SETTING, "true" if own_thread.isChecked() else "false")
        put(refresh_rate.SETTING, "true" if refresh_box.isChecked() else "false")
        put("nerd_probe", probe.currentData())
        put("nerd_demux_max_mb", cache.currentData())
        put("nerd_mpv_config_dir", conf_dir.text().strip())
        put("nerd_shaders", shaders.toPlainText().strip())
        put("nerd_mpv_options", raw.toPlainText().strip())
        put("nerd_adelay_per_channel", "true" if adelay.isChecked() else "false")
        put(local_buffer.PLAYER_KEY, "true" if rewind_player.isChecked() else "false")
        put("nerd_hls_quality", hls_q.currentData())
        put("nerd_hls_max_kbps", str(hls_spin.value()))
        out.update(latency_values())
        return out
    return values


def _build_serve(ctx: _Ctx) -> _Serve:
    """Remote and automation: the remote API and sharing, who reaches them,
    server mode, webhooks and MQTT. Its values() and the port it is on."""
    n, at, val, check, lines = ctx.n, ctx.at, ctx.val, ctx.check, ctx.lines
    settings, switch, playlists = ctx.settings, ctx.switch, ctx.playlists
    remote, server, server_open = ctx.remote, ctx.server, ctx.server_open
    if "serve" in ctx.sub:
        at("serve").sections([tr("hs_title"), tr("nerd_tab_share"),
                              tr("nerd_card_hooks") + " · " + tr("nerd_card_mqtt"), tr("nav_recordings")])
    # -- remote control and sharing --------------------------------------------------------
    from ..core import remote_api
    c = at("serve").card(tr("nerd_card_remote"), section=2)
    remote_on = ToggleSwitch(n.flag("nerd_remote"))
    remote_on.setAccessibleName(tr("nerd_remote"))
    c.row(tr("nerd_remote"), remote_on, tr("nerd_remote_hint"),
          search="remote API HTTP REST Home Assistant curl script control")
    # A word joiner after each "/": a path is never broken after its slash.
    c.note(tr("nerd_remote_calls").replace("/", "/\u2060"))

    c = at("serve").card(tr("nerd_card_share"), section=2)
    share_on = ToggleSwitch(n.flag("nerd_share"))
    share_on.setAccessibleName(tr("nerd_share"))
    c.row(tr("nerd_share"), share_on, tr("nerd_share_hint"),
          search="server share M3U XMLTV Kodi VLC playlist guide")
    copy_m3u = QPushButton(tr("nerd_share_copy_m3u"))
    copy_epg = QPushButton(tr("nerd_share_copy_epg"))
    new_share = QPushButton(tr("nerd_share_new_address"))
    new_share.setToolTip(tr("nerd_share_new_address_tip"))
    addresses = QWidget()
    actions = FlowLayout(addresses)
    for button in (copy_m3u, copy_epg, new_share):
        actions.addWidget(button)
    c.row(tr("nerd_share_addresses"), below=addresses,
          hint=tr("nerd_share_addresses_hint") + " " + tr("nerd_share_token_own"),
          search="address URL copy playlist guide")

    c = at("serve").card(tr("nerd_card_access"), section=2)
    who = combo([("local", "nerd_remote_local"), ("lan", "nerd_remote_home")],
                "lan" if n.flag("nerd_remote_lan") else "local")
    c.row(tr("nerd_remote_who"), who, tr("nerd_remote_who_hint"), search="LAN network localhost listen")
    port = Stepper(lo=1024, hi=65535, value=n.num("nerd_remote_port", remote_api.DEFAULT_PORT), width=150)
    c.row(tr("nerd_remote_port"), port, tr("nerd_remote_port_hint"), search="port")
    token = QLineEdit(val("nerd_remote_token"))
    token.setReadOnly(True)
    token.setMinimumWidth(120)      # beside its buttons it was a stump
    token.setEchoMode(QLineEdit.EchoMode.Password)
    token.setAccessibleName(tr("nerd_remote_token"))
    copy_tok = QPushButton(tr("problem_copy"))
    new_tok = QPushButton(tr("nerd_remote_new_token"))
    drop_tok = QPushButton(tr("nerd_remote_drop_token"))
    drop_tok.setToolTip(tr("nerd_remote_drop_token_tip"))

    # The shared lists' own token (remote_api.SHARE_TOKEN_KEY): in the
    # addresses copied for the other player, never the remote control's.
    share_token = [val(remote_api.SHARE_TOKEN_KEY).strip()]

    def wanted_remote() -> dict:
        return {"remote": switch.isChecked() and remote_on.isChecked(),
                "share": switch.isChecked() and share_on.isChecked(),
                "port": port.value(), "host": "0.0.0.0" if who.currentData() == "lan" else "127.0.0.1",
                "token": token.text().strip(), "share_token": share_token[0]}

    def ensure_token(*_a) -> None:
        if (remote_on.isChecked() or share_on.isChecked()) and not token.text().strip():
            token.setText(remote_api.new_token())
        if share_on.isChecked() and not share_token[0]:
            share_token[0] = remote_api.new_token()
    remote_on.toggled.connect(ensure_token)
    share_on.toggled.connect(ensure_token)

    def address(path: str) -> str:
        ips = remote_api.lan_addresses() if who.currentData() == "lan" else []
        ensure_token()
        if not share_token[0]:
            share_token[0] = remote_api.new_token()     # copied before sharing is on: kept on Close
        return f"http://{(ips or ['127.0.0.1'])[0]}:{port.value()}{path}?token={share_token[0]}"

    def flash(btn: QPushButton, words: str) -> None:
        from PyQt6.QtCore import QTimer
        label = btn.text()
        btn.setText(words)
        QTimer.singleShot(1500, lambda: btn.setText(label) if not sip.isdeleted(btn) else None)

    def copy(btn: QPushButton, text: str) -> None:
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        flash(btn, "✓ " + tr("problem_copied"))
    copy_m3u.clicked.connect(lambda _c=False: copy(copy_m3u, address("/playlist.m3u")))
    copy_epg.clicked.connect(lambda _c=False: copy(copy_epg, address("/guide.xml.gz")))
    copy_tok.clicked.connect(lambda _c=False: (ensure_token(), copy(copy_tok, token.text().strip())))
    # Each token renewed alone, so renewing one never shuts out the other's
    # users: New token the remote control's (Home Assistant, scripts), New
    # playlist address the shared lists' (the TVs, Kodi, VLC).
    new_tok.clicked.connect(lambda _c=False: token.setText(remote_api.new_token()))

    def renew_share() -> None:
        share_token[0] = remote_api.new_token()
        remote_line.changed()
    new_share.clicked.connect(lambda _c=False: renew_share())

    def drop_token() -> None:
        """Nobody gets in without a token: both off; turning one on again
        makes a new token."""
        remote_on.setChecked(False)
        share_on.setChecked(False)
        share_token[0] = ""
        token.setText("")
    drop_tok.clicked.connect(lambda _c=False: drop_token())

    def remote_job() -> Any:
        if remote is None:
            return None
        ensure_token()
        st = remote(wanted_remote())
        args = (st["host"], st["port"], st["token"], st["remote"], st["share"], st["running"], st["error"])
        return lambda: remote_api.check_server(*args)
    remote_line = check(remote_job, tr("nerd_ck_title_remote"), test=True, test_text=tr("nerd_ck_test_remote"))
    for sig in (remote_on.toggled, share_on.toggled, who.currentIndexChanged, port.valueChanged, token.textChanged):
        sig.connect(remote_line.changed)
    tok_row = QHBoxLayout()
    tok_row.setSpacing(8)
    tok_row.addWidget(token, 1)
    tok_row.addWidget(copy_tok)
    tok_row.addWidget(new_tok)
    tok_row.addWidget(drop_tok)
    c.row(tr("nerd_remote_token"), tok_row, tr("nerd_remote_token_hint"), stretch_control=True,
          search="token password secret key", below=remote_line)
    c.note(tr("nerd_applies_remote"))

    # -- server mode: dopeIPTV as the home's server ----------------------------------------
    server_values = _server_card(at("serve"), n, settings, lines, playlists, server, server_open,
                                 ctx.home_advanced)

    # -- events pushed out: webhooks and MQTT ------------------------------------------------
    hooks = _events_cards(at("serve"), n, lines)

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        put("nerd_remote", "true" if remote_on.isChecked() else "false")
        put("nerd_share", "true" if share_on.isChecked() else "false")
        put("nerd_remote_lan", "true" if who.currentData() == "lan" else "false")
        put("nerd_remote_port", port.value())
        put("nerd_remote_token", token.text().strip())
        put(remote_api.SHARE_TOKEN_KEY, share_token[0])
        out.update(hooks())
        out.update(server_values())
        return out

    def on_port() -> int | None:
        """The port it answers on while the remote API, sharing or server
        mode is on, else None (the summary in Nerd's list of parts)."""
        if remote_on.isChecked() or share_on.isChecked():
            return port.value()
        from ..services.home_server import switch_on
        if switch_on(settings):
            return server_values.port()  # type: ignore[attr-defined]
        return None
    return _Serve(values, on_port, getattr(server_values, "follow", None),
                  getattr(server_values, "door", None), getattr(server_values, "written", None))


def _build_recordings(ctx: _Ctx) -> Callable[[], dict[str, str]]:
    """Recordings (on Remote and automation's page): the file names, the
    folder's check and the command after one. Returns its values()."""
    at, val, check, rec_dir = ctx.at, ctx.val, ctx.check, ctx.rec_dir
    # -- recordings: names, the folder, what follows ------------------------------------------
    from ..core import rec_extras
    c = at("rec").card(tr("nerd_card_rec_files"), section=4)
    template = QLineEdit(val("nerd_rec_template"))
    template.setPlaceholderText(rec_extras.DEFAULT_TEMPLATE)

    def template_job() -> Any:
        text = template.text()
        return lambda: rec_extras.check_template(text)
    tpl_line = check(template_job, tr("nerd_ck_title_tpl"))
    template.textChanged.connect(tpl_line.changed)
    c.row(tr("nerd_rec_template"), template, tr("nerd_rec_template_hint"), stretch_control=True,
          search="file name template folder recording", below=tpl_line)
    c.note(tr("nerd_rec_fields"))

    c = at("rec").card(tr("nerd_card_rec_folder"), section=4)

    def folder_job() -> Any:
        folder = rec_dir() if rec_dir is not None else ""
        return lambda: rec_extras.check_folder(folder)
    folder_line = check(folder_job, tr("nerd_ck_title_recdir"))
    c.widget(folder_line, "recording folder network share NAS free space")
    c.note(tr("nerd_rec_folder_note"))

    c = at("rec").card(tr("nerd_card_rec_after"), section=4)
    post = QLineEdit(val("nerd_rec_post"))
    post.setPlaceholderText('comskip "{path}"')

    def post_job() -> Any:
        cmd = post.text().strip()
        return (lambda: rec_extras.check_post(cmd)) if cmd else None
    post_line = check(post_job, tr("nerd_ck_title_post"), test=True,
                      test_text=tr("nerd_ck_test_post"))
    c.row(tr("nerd_rec_post"), post, tr("nerd_rec_post_hint") + " " + tr("nerd_rec_post_shell"),
          stretch_control=True,
          search="command script comskip post-processing after recording", below=post_line)
    c.note(tr("nerd_applies_rec"))

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        put("nerd_rec_template", template.text().strip())
        put("nerd_rec_post", post.text().strip())
        return out
    return values


def _build_diag(ctx: _Ctx) -> Callable[[], dict[str, str]]:
    """Diagnostics: the logs, the diagnostics to copy, how the video is
    drawn, Test connection, stream analysis, stats over the video, stream
    health and what is in use now. Returns its values()."""
    n, at, val, src, parent, settings = ctx.n, ctx.at, ctx.val, ctx.src, ctx.parent, ctx.settings
    sub, health_store, in_use, analysis = ctx.sub, ctx.health_store, ctx.in_use, ctx.analysis
    # -- diagnostics: the logs, the app's own report, the connection ------------------------
    # On a page of its own the page's title says it already.
    c = at("diag").card("" if "diag" in sub else tr("nerd_card_diag"))
    level = combo([("info", "nerd_log_info"), ("debug", "nerd_log_debug")], val("nerd_log_level", "info"))
    c.row(tr("nerd_log_level"), level, tr("nerd_log_level_hint"), search="log debug")
    log_file = c.toggle(tr("nerd_log_file"), n.flag("nerd_log_file"), tr("nerd_log_file_hint"))
    open_logs = QPushButton(tr("nerd_open_logs"))

    def open_log_folder() -> None:
        from ..core.xdg import open_folder
        os.makedirs(log_dir(), exist_ok=True)
        open_folder(log_dir())
    open_logs.clicked.connect(open_log_folder)
    from ..core.snap import real_home
    home = real_home()
    shown_dir = "~" + log_dir()[len(home):] if log_dir().startswith(home) else log_dir()
    c.row(tr("nerd_log_folder"), open_logs, shown_dir, search="log logs folder")
    info_btn = QPushButton(tr("nerd_show_diag"))

    def show_diag() -> None:
        from .dialogs import ProblemDialog
        ProblemDialog(parent, tr("nerd_diag_title"), tr("nerd_diag_summary"),
                      diagnostics(settings), state="info").exec()
    info_btn.clicked.connect(show_diag)
    c.row(tr("nerd_diag_row"), info_btn, tr("nerd_diag_hint"), search="diagnostics bug report copy")
    # How the player draws its picture now (core/video_mode.py), so a
    # fallback to the window's thread never goes unnoticed.
    chip, why = video_path_chip()
    c.row(tr("nerd_video_path"), chip, tr("nerd_video_path_hint"),
          search="video thread drawing render OpenGL fallback", below=why)
    # The active source's connection, step by step (core/conn_test.py).
    conn_btn = QPushButton(tr("ct_button"))

    def test_connection() -> None:
        s = src()
        if not s:
            from .dialogs import ProblemDialog
            ProblemDialog(parent, tr("ct_title"), tr("nerd_ck_no_source"), "-", state="info").exec()
            return
        from ..providers.client import make_client
        from .conn_test_dialog import ConnTestDialog
        ConnTestDialog(parent, dict(s), settings, make_client).exec()
    conn_btn.clicked.connect(test_connection)
    c.row(tr("ct_row"), conn_btn, tr("ct_row_hint"),
          search="connection test DNS TLS speed Mbit throughput ping")
    # The stream that plays, packet by packet (core/ts_analysis.py): its
    # window opens over the player, from the player's menu as well.
    if analysis is not None:
        tsa_btn = QPushButton(tr("tsa_open"))
        tsa_btn.clicked.connect(lambda _c=False: analysis())
        c.row(tr("tsa_row"), tsa_btn, tr("tsa_row_hint"),
              search="TS analysis transport stream TR 101 290 PID PMT PCR jitter "
                     "continuity CC errors bitrate scrambled")

    # -- diagnostics: stats over the video --------------------------------------------------
    c = at("diag").card(tr("nerd_card_view"))
    overlay = c.toggle(tr("nerd_overlay"), n.flag("nerd_overlay_more", True), tr("nerd_overlay_hint"))
    c.note(tr("nerd_intro"))

    # -- diagnostics: stream health -------------------------------------------------------
    from ..core import health
    own_store = health.StreamHealth(settings) if health_store is None else None

    def store_now() -> Any:
        return health_store() if health_store is not None else own_store
    c = at("diag").card(tr("nerd_card_health"))
    health_on = ToggleSwitch(n.flag(health.SWITCH))
    health_on.setAccessibleName(tr("nerd_health"))
    c.row(tr("nerd_health"), health_on, tr("nerd_health_hint"),
          search="stream health statistics start time failures drops reconnects")
    worst = HealthList()
    c.widget(worst, "worst channels slowest start failures")
    clear_health = QPushButton(tr("nerd_health_clear"))

    def show_worst() -> None:
        rows = store_now().worst(10)
        worst.fill(rows)
        clear_health.setEnabled(bool(rows))

    def forget_health() -> None:
        store_now().clear()
        show_worst()
    clear_health.clicked.connect(lambda _c=False: forget_health())
    c.layout_row(_hbox(clear_health), "clear stream health")
    c.note(tr("nerd_applies_stream"))
    show_worst()
    at("diag").installEventFilter(_OnShow(at("diag"), show_worst))

    # -- diagnostics: what is in use now (read-only) -----------------------------------------
    if in_use is not None:
        c = at("diag").card(tr("inuse_title"))
        used = InUseList()
        c.widget(used, "in use now connections tuners transponder box recording TV")

        def show_used() -> None:
            in_use(used.fill)
        at("diag").installEventFilter(_OnShow(at("diag"), show_used))

    def values() -> dict[str, str]:
        out: dict[str, str] = {}

        def put(key: str, value: Any) -> None:
            out[key] = str(value)
        put("nerd_log_level", level.currentData())
        put("nerd_log_file", "true" if log_file.isChecked() else "false")
        put("nerd_overlay_more", "true" if overlay.isChecked() else "false")
        put("nerd_health", "true" if health_on.isChecked() else "false")
        return out
    return values


def _server_card(page: SettingsPage, n: nerd.Nerd, settings: Any, lines: list[CheckLine],
                 playlists: Callable[[], tuple[list[dict], str | None]] | None,
                 state: Callable[[], dict] | None,
                 opener: Callable[[], bool] | None,
                 home_advanced: Callable[[], None]) -> Callable[[], dict[str, str]]:
    """Server mode (services/home_server.py): the way to its switch - on
    Settings > Home server since 1.7.4 (ui/set_home_run.py) -, whether
    it starts with the computer (ui/nerd_autostart.py), channels at once,
    the port, the sources served,
    the addresses and how it stands. Returns what the card holds, as the
    settings it is stored as. Its page opens by *opener* with no secret in
    its address - the browser then asked about in the window (never the
    admin token on a command line)."""
    import json

    from ..services import home_server as hs
    c = page.card(tr("nerd_card_server"), section=1)
    # The switch is Home server's (one setting, one place): a way to it here.
    c.link(tr("nerd_server"), tr("nerd_server_where"), tr("hs_title"), home_advanced,
           search="server HDHomeRun Plex Jellyfin Emby tuner restream switch on off")
    # Start with the computer (ui/nerd_autostart.py): the system's own entry,
    # not among the card's values - never synced, never from a backup.
    from . import nerd_autostart
    nerd_autostart.add(c, settings)
    tuners = Stepper(lo=0, hi=hs.MAX_TUNERS, value=n.num(hs.K_TUNERS, 0), width=190)
    tuners.spin.setSpecialValueText(tr("nerd_server_tuners_auto"))
    c.row(tr("srv_tuners"), tuners, tr("srv_tuners_hint"),
          search="tuners connections at once limit account")
    port = Stepper(lo=1024, hi=65535, value=n.num(hs.K_PORT, hs.DEFAULT_PORT), width=150)
    from ..core.nerd_check import OK, WARN, Check

    def port_refused() -> bool:
        # The API's own port or another of the app's servers' (as the API's
        # PATCH and the page refuse it): said under the field, never stored.
        # The port stored already stays itself.
        v = port.value()
        return v != n.num(hs.K_PORT, hs.DEFAULT_PORT) and v in hs.avoided_ports(settings)

    def port_kept() -> int:
        return n.num(hs.K_PORT, hs.DEFAULT_PORT) if port_refused() else port.value()

    def port_job() -> Any:
        return (lambda: Check(WARN, "hs_adm_port_refused")) if port_refused() else None
    port_line = CheckLine(port_job, tr("nerd_remote_port"))
    lines.append(port_line)
    port.valueChanged.connect(port_line.changed)
    c.row(tr("nerd_remote_port"), port, tr("srv_port_hint"), search="port", below=port_line)
    chosen = hs.parse_sources(n.get(hs.K_SOURCES))
    sources = (playlists()[0] if playlists is not None else []) or []
    chips: list[tuple[str, Chip]] = []
    for pl in sources:
        pid = str(pl.get("id") or "")
        if pid and pl.get("kind") != "local":
            chips.append((pid, Chip(str(pl.get("name") or pl.get("server") or pid), pid in chosen)))
    if chips:
        c.widget(ChipGroups([(tr("nerd_server_sources"), [ch for _p, ch in chips])]),
                 tr("nerd_server_sources") + " " + " ".join(ch.text() for _p, ch in chips))
        c.note(tr("nerd_server_sources_hint"))
    adult = ToggleSwitch(n.flag(hs.K_ADULT))
    adult.setAccessibleName(tr("srv_adult"))
    c.row(tr("srv_adult"), adult, tr("srv_adult_hint"),
          search="adult adults 18+ XXX parental lineup playlist share")
    c = page.card(tr("nerd_card_access"), section=1)
    # The Xtream output and /metrics (services/server_xtream.py,
    # services/server_metrics.py): off; their logins are made on the server's
    # page or with dopeiptvctl.
    xtream = ToggleSwitch(n.flag(hs.K_XTREAM))
    xtream.setAccessibleName(tr("srv_xtream"))
    c.row(tr("srv_xtream"), xtream, tr("srv_xtream_hint"),
          search="Xtream IPTV app player login player_api output")
    # The web player (services/web_player.py): off; a browser pairs with a
    # pairing code as a device does.
    web = ToggleSwitch(n.flag(hs.K_WEB))
    web.setAccessibleName(tr("srv_web"))
    c.row(tr("srv_web"), web, tr("srv_web_hint"),
          search="web player browser /web/ watch HLS pairing output")
    metrics = ToggleSwitch(n.flag(hs.K_METRICS))
    metrics.setAccessibleName(tr("srv_metrics"))
    c.row(tr("srv_metrics"), metrics, tr("srv_metrics_hint"),
          search="metrics Prometheus Grafana monitoring /metrics token")
    # Who may use the tuner without its token (hs.K_OPEN): nobody unless the
    # person lets a device in - its address then needs no token.
    # Never ran_before here: a device id with no door is also what a restore
    # of a backup without server mode leaves - the window stays closed.
    open_was = hs.open_mode_of(settings)
    hosts_was = hs.parse_open_hosts(settings.value(hs.K_OPEN_HOSTS, "") or "")[0]
    # The door as the card was built - or last written or followed: the
    # person's own choice is what differs from it. The door is one: a
    # change to either part writes both as shown, and its marks (told, the
    # device that opened it, a backup's) go with it.
    door_base: dict[str, Any] = {"open": open_was, "hosts": hosts_was,
                                 "stored": settings.value(hs.K_OPEN) is not None}
    # The devices' field had a change behind it while it was typed in: it
    # follows once the focus leaves it, if the person left it as it was.
    hosts_behind: dict[str, Any] = {"again": None}
    open_box = combo([(hs.OPEN_OFF, tr("srv_open_off")), (hs.OPEN_DEVICES, tr("srv_open_devices")),
                      (hs.OPEN_HOME, tr("srv_open_home"))], open_was)

    def open_job() -> Any:
        # What the tuner is open to, in plain words - whichever is chosen.
        # A change behind the devices' field waits for its focus to leave
        # it (``follow``): meanwhile the devices are those the tuner lets in
        # now, stored - never fewer than it does - the field as typed.
        mode = str(open_box.currentData() or hs.OPEN_OFF)
        text = open_hosts.text() if hosts_behind["again"] is None \
            else str(settings.value(hs.K_OPEN_HOSTS, "") or "")
        hosts = hs.parse_open_hosts(text)[0]

        def look() -> Any:
            key, params = hs.exposure(mode, hosts, hs.home_networks() if mode == hs.OPEN_HOME else ())
            return Check(OK if mode == hs.OPEN_OFF else WARN, key, params)
        return look
    open_line = CheckLine(open_job, tr("srv_open"))
    lines.append(open_line)
    access = c.row(tr("srv_open"), open_box, tr("srv_open_hint"),
                   search="token tuner Plex without token devices network HDHomeRun security",
                   below=open_line)
    open_hosts = QLineEdit(n.get(hs.K_OPEN_HOSTS))
    open_hosts.setPlaceholderText("192.168.1.20, 192.168.1.21")

    def hosts_job() -> Any:
        good, bad = hs.parse_open_hosts(open_hosts.text())
        if bad:
            return lambda: Check(WARN, "srv_open_hosts_bad", {"n": bad[0]})
        if not good:
            return lambda: Check(WARN, "srv_open_hosts_none")
        return lambda: Check(OK, "srv_open_hosts_ok", {"n": len(good)})
    hosts_line = CheckLine(hosts_job, tr("srv_open_hosts"))
    lines.append(hosts_line)
    open_hosts.textChanged.connect(hosts_line.changed)
    open_hosts.textChanged.connect(open_line.changed)
    hosts_row = c.row(tr("srv_open_hosts"), open_hosts, tr("srv_open_hosts_hint"),
                      stretch_control=True, search="address addresses devices Plex token",
                      below=hosts_line)
    c.dependent_rows(access, [hosts_row], lambda: open_box.currentData() == hs.OPEN_DEVICES,
                     open_box.currentIndexChanged)
    open_box.currentIndexChanged.connect(open_line.changed)

    def token() -> str:
        got = str(settings.value(hs.K_TOKEN, "") or "").strip()
        if not got:
            got = hs.read_config(settings).token
        return got

    def base() -> str:
        from ..core.remote_api import lan_addresses
        return f"http://{(lan_addresses() or ['127.0.0.1'])[0]}:{port.value()}"

    open_btn = QPushButton(tr("nerd_server_open"))
    copy_tuner = QPushButton(tr("nerd_server_copy_tuner"))
    copy_m3u = QPushButton(tr("nerd_server_copy_m3u"))

    def flash(btn: QPushButton, words: str) -> None:
        from PyQt6.QtCore import QTimer
        label = btn.text()
        btn.setText(words)
        QTimer.singleShot(1500, lambda: btn.setText(label) if not sip.isdeleted(btn) else None)

    def copy(btn: QPushButton, text: str) -> None:
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        flash(btn, "✓ " + tr("problem_copied"))

    def open_page() -> None:
        # Its bare address (services/home_server.PageKeys): the browser asks
        # to be allowed and the window asks the person - nothing secret on
        # the browser's command line. False: the server is not up.
        if opener is None or not opener():
            flash(open_btn, tr("nerd_ck_server_off"))
    open_btn.clicked.connect(lambda _c=False: open_page())
    def tuner_address() -> str:
        if open_box.currentData() == hs.OPEN_OFF:
            return f"{base()}/t/{token()}"
        return base()
    copy_tuner.clicked.connect(lambda _c=False: copy(copy_tuner, tuner_address()))
    copy_m3u.clicked.connect(lambda _c=False: copy(copy_m3u, f"{base()}/playlist.m3u?token={token()}"))

    def job() -> Any:
        if state is None:
            return None
        st = state()
        taken_port = int(st.get("taken") or 0)
        avoid = [int(p) for p in st.get("avoid") or []]

        def look() -> Any:
            # Its port in use: whose it is, and the next one free (loopback).
            taken = hs.look_at_port(taken_port, avoid) if taken_port else None
            return hs.check_server(bool(st.get("on")), bool(st.get("running")),
                                   int(st.get("port") or 0), str(st.get("error") or ""),
                                   st.get("status"), st.get("addresses"), taken)
        return look

    def offer(result: Any) -> tuple[str, Callable[[], None]] | None:
        failed = result.state in (nerd_check.FAIL, nerd_check.WARN)
        free = result.params.get("free") if failed else None
        if type(free) is not int:
            return None
        # Set as the person would set it: Settings stores it a moment later
        # and the server starts there; the line then looks again.
        return tr("nerd_server_use_port", port=free), lambda: port.setValue(free)
    line = CheckLine(job, tr("nerd_card_server"), test=True, action=offer)
    line.auto = True            # it only reads how the server stands
    lines.append(line)
    # The port changed (the switch: Home server's commit follows it here):
    # how it stands once Settings has applied it.
    port.valueChanged.connect(line.look_again)
    # The three buttons on a line of their own: in a row's control column
    # their words were cut off.
    addresses = page.card(tr("srv_addresses"), section=1)
    addresses.buttons(open_btn, copy_tuner, copy_m3u,
                      search=tr("srv_addresses") + " address URL copy browser tuner playlist token")
    addresses.widget(line, tr("nerd_card_server"))
    addresses.note(tr("srv_addr_tuner_hint"))
    # The .strm files' own key (core/strm_served.py): forgotten, every file
    # exported stops working until the next export writes a new one.
    forget_btn = QPushButton(tr("strm_forget_yes"), objectName="Danger")
    forget_btn.setAccessibleName(tr("strm_forget"))

    def forget_keys() -> None:
        from ..core import strm_served
        from . import message_box
        if message_box.confirm(page, tr("strm_forget"), tr("strm_forget_ask"), default_yes=False,
                               danger=True, yes=tr("strm_forget_yes")):
            strm_served.forget(settings)
            message_box.information(page, tr("strm_forget"), tr("strm_forgotten"))
    forget_btn.clicked.connect(lambda _c=False: forget_keys())
    addresses.row(tr("strm_forget"), forget_btn, tr("strm_forget_hint"),
                  search="strm key Jellyfin Emby Kodi forget files")

    def values() -> dict[str, str]:
        picked = {pid: chosen.get(pid, []) for pid, chip in chips if chip.isChecked()}
        out = {hs.K_TUNERS: str(tuners.value()),
               hs.K_PORT: str(port_kept()),
               hs.K_ADULT: "true" if adult.isChecked() else "false",
               hs.K_XTREAM: "true" if xtream.isChecked() else "false",
               hs.K_WEB: "true" if web.isChecked() else "false",
               hs.K_METRICS: "true" if metrics.isChecked() else "false",
               hs.K_OPEN_HOSTS: ", ".join(hs.parse_open_hosts(open_hosts.text())[0]),
               hs.K_SOURCES: json.dumps(picked, sort_keys=True) if picked else ""}
        mode = str(open_box.currentData() or hs.OPEN_OFF)
        # Stored once chosen, or once stored: a page only looked at writes
        # nothing (the server stores what it found the first time it starts).
        if mode != door_base["open"] or door_base["stored"]:
            out[hs.K_OPEN] = mode
        return out

    def door(out: dict[str, str]) -> dict[str, str]:
        """What goes with what the page writes (*out*: the person's changes).
        The door changed here - its mode or its devices - is written whole,
        both parts as the card shows them, so the tuner is never open to
        what the card does not show (a change behind one part while the
        person chose the other); no paired device's choice nor a backup's
        to name any more; home with its warning in sight - chosen here, or
        over a narrower door stored - nothing to tell again. The marks read
        from what is stored now, every time the card writes the door (never
        compared with what the page showed). Server mode on (as stored:
        Home server's commit, which runs first, stores a door with the
        switch) with no door stored: the door as the card shows it goes
        with the commit - else
        the server's first start took the switch for one from before 1.6.9
        and opened the tuner to every device while the card said nobody.
        Devices typed while they were hidden - Devices picked, an address
        typed, the mode the card had picked again - choose no mode: a mode
        stored behind the card meanwhile stays and the card shows it, the
        devices alone written for when they are let in; no mark changes."""
        mode = str(open_box.currentData() or hs.OPEN_OFF)
        got: dict[str, str] = {}
        if hs.K_OPEN in out or hs.K_OPEN_HOSTS in out:
            hosts = ", ".join(hs.parse_open_hosts(open_hosts.text())[0])
            had = settings.value(hs.K_OPEN)
            behind = hs.open_mode_of(settings) if had is not None else mode
            if mode == door_base["open"] and mode != hs.OPEN_DEVICES and behind != mode:
                at = open_box.findData(behind)
                if at >= 0:
                    open_box.setCurrentIndex(at)
                return {hs.K_OPEN: behind, hs.K_OPEN_HOSTS: hosts}
            got[hs.K_OPEN] = mode
            got[hs.K_OPEN_HOSTS] = hosts
            wider = had is not None and hs.open_mode_of(settings) != hs.OPEN_HOME
            if mode == hs.OPEN_HOME and (out.get(hs.K_OPEN) == hs.OPEN_HOME or wider):
                got[hs.K_OPEN_TOLD] = "true"
                got[hs.K_OPEN_RETOLD] = "true"
            if str(settings.value(hs.K_OPEN_BY, "") or "").strip():
                got[hs.K_OPEN_BY] = ""
            if hs.read_flag(settings.value(hs.K_OPEN_RESTORED, False)):
                got[hs.K_OPEN_RESTORED] = ""
        elif out and hs.switch_on(settings) and settings.value(hs.K_OPEN) is None:
            got[hs.K_OPEN] = mode
        return got

    def written(done: dict[str, str]) -> None:
        """What the page stored: the door as written is the card's now - a
        choice back to what it was built with is a change again, and a
        change behind it is followed again."""
        if hs.K_OPEN in done:
            door_base["open"], door_base["stored"] = done[hs.K_OPEN], True
        if hs.K_OPEN_HOSTS in done:
            door_base["hosts"] = hs.parse_open_hosts(done[hs.K_OPEN_HOSTS])[0]

    def hosts_left() -> None:
        # The focus left the devices' field: a change behind it while it was
        # in it followed now - through the page's follow, so a field the
        # person changed meanwhile stays theirs.
        again, hosts_behind["again"] = hosts_behind["again"], None
        if again is not None and not sip.isdeleted(open_hosts):
            again({hs.K_OPEN_HOSTS})
    _FocusLeft(open_hosts, hosts_left)

    def follow(keys: set[str], again: Callable[[set[str]], None] | None = None) -> set[str]:
        """The server's settings changed behind the card (*keys*, those the
        person left alone here): each control shows what is stored now. The
        devices' field never while it has the focus - once the focus leaves
        it, through *again* (the page's follow). A control the person
        changed and the page has yet to write (Settings writes a moment
        after a change) stays theirs, the door's two controls together -
        the door's keys returned, to be followed after the next commit
        where it did not write the door."""
        nonlocal chosen
        if hs.K_TUNERS in keys:
            tuners.setValue(n.num(hs.K_TUNERS, 0))
        if hs.K_PORT in keys:
            port.setValue(n.num(hs.K_PORT, hs.DEFAULT_PORT))
        for key, box in ((hs.K_ADULT, adult), (hs.K_XTREAM, xtream), (hs.K_WEB, web),
                         (hs.K_METRICS, metrics)):
            if key in keys:
                box.setChecked(n.flag(key))
        if hs.K_ON in keys:
            line.look_again()           # the switch, on Home server: how it stands now
        if hs.K_SOURCES in keys:
            chosen = hs.parse_sources(n.get(hs.K_SOURCES))
            for pid, chip in chips:
                chip.setChecked(pid in chosen)
        as_base = (str(open_box.currentData() or hs.OPEN_OFF),
                   hs.parse_open_hosts(open_hosts.text())[0]) == (door_base["open"], door_base["hosts"])
        if not as_base:
            # The door is being chosen here: the person's, for now.
            return {k for k in keys if k in (hs.K_OPEN, hs.K_OPEN_HOSTS)}
        if hs.K_OPEN in keys:
            mode = hs.open_mode_of(settings)
            at = open_box.findData(mode)
            if at >= 0:
                open_box.setCurrentIndex(at)
            door_base["open"], door_base["stored"] = mode, settings.value(hs.K_OPEN) is not None
        if hs.K_OPEN_HOSTS in keys:
            if open_hosts.hasFocus():
                hosts_behind["again"] = again
                open_line.changed()             # the devices let in now, said meanwhile
            else:
                hosts = hs.parse_open_hosts(settings.value(hs.K_OPEN_HOSTS, "") or "")[0]
                open_hosts.setText(", ".join(hosts))
                door_base["hosts"] = hosts
        return set()
    values.port = port_kept  # type: ignore[attr-defined]
    values.follow = follow  # type: ignore[attr-defined]
    values.door = door  # type: ignore[attr-defined]
    values.written = written  # type: ignore[attr-defined]
    return values


def _events_cards(page: SettingsPage, n: nerd.Nerd, lines: list[CheckLine]) -> Callable[[], dict[str, str]]:
    """Events pushed out (core/events.py): webhooks and MQTT, each with a
    Test that sends a test event and says whether it arrived. Returns what
    the cards hold, as the settings they are stored as."""
    from ..core import events
    from ..core.nerd_check import FAIL, INFO, WARN, Check

    def flag(sw: ToggleSwitch) -> str:
        return "true" if sw.isChecked() else "false"

    # -- webhooks ------------------------------------------------------------------
    c = page.card(tr("nerd_card_hooks"), section=3)
    hooks_on = ToggleSwitch(n.flag("nerd_hooks"))
    hooks_on.setAccessibleName(tr("nerd_hooks"))
    hooks_row = c.row(tr("nerd_hooks"), hooks_on, tr("nerd_hooks_hint"),
                      search="webhook webhooks events push POST JSON Home Assistant Node-RED automation")
    c.note(tr("nerd_events_what"))
    urls = text_box(n.get("nerd_hooks_urls"), "http://homeassistant.local:8123/api/webhook/…", 3)
    urls.setAccessibleName(tr("nerd_hooks_urls"))
    header = QLineEdit(n.get("nerd_hooks_header"))
    header.setEchoMode(QLineEdit.EchoMode.Password)
    header.setPlaceholderText("Authorization: Bearer …")
    header.setAccessibleName(tr("nerd_hooks_header"))

    def hooks_preview() -> Check | None:
        if not hooks_on.isChecked():
            return Check(INFO, "nerd_ck_events_off")
        good, bad = events.hook_urls(urls.toPlainText())
        if bad:
            return Check(WARN, "nerd_ck_hooks_bad", {"n": bad[0]})
        return None if good else Check(FAIL, "nerd_ck_hooks_none")

    def hooks_job() -> Any:
        good = events.hook_urls(urls.toPlainText())[0]
        if not hooks_on.isChecked() or not good:
            return None
        head = events.hook_header(header.text())
        return lambda: events.check_hooks(good, head)
    hooks_line = CheckLine(hooks_job, tr("nerd_card_hooks"), test=True, preview=hooks_preview)
    lines.append(hooks_line)
    shown = [c.row(tr("nerd_hooks_urls"), urls, tr("nerd_hooks_urls_hint"), stretch_control=True,
                   search="webhook address URL"),
             c.row(tr("nerd_hooks_header"), header, tr("nerd_hooks_header_hint"), stretch_control=True,
                   search="webhook header token Authorization Bearer secret", below=hooks_line)]
    c.dependent_rows(hooks_row, shown, hooks_on.isChecked, hooks_on.toggled)
    for sig in (hooks_on.toggled, urls.textChanged, header.textChanged):
        sig.connect(hooks_line.changed)

    # -- MQTT -----------------------------------------------------------------------
    c = page.card(tr("nerd_card_mqtt"), section=3)
    mqtt_on = ToggleSwitch(n.flag("nerd_mqtt"))
    mqtt_on.setAccessibleName(tr("nerd_mqtt"))
    mqtt_row = c.row(tr("nerd_mqtt"), mqtt_on, tr("nerd_mqtt_hint"),
                     search="MQTT broker Mosquitto Home Assistant Node-RED publish topic events")
    host = QLineEdit(n.get("nerd_mqtt_host"))
    host.setPlaceholderText("homeassistant.local")
    host.setAccessibleName(tr("nerd_mqtt_host"))
    port = Stepper(lo=1, hi=65535, value=n.num("nerd_mqtt_port", 1883), width=150)
    tls = ToggleSwitch(n.flag("nerd_mqtt_tls"))
    tls.setAccessibleName(tr("nerd_mqtt_tls"))

    def tls_port(on: bool) -> None:
        if on and port.value() == 1883:
            port.setValue(8883)
        elif not on and port.value() == 8883:
            port.setValue(1883)
    tls.toggled.connect(tls_port)
    user = QLineEdit(n.get("nerd_mqtt_user"))
    user.setPlaceholderText(tr("login_username"))
    user.setAccessibleName(tr("login_username"))
    password = QLineEdit(n.get("nerd_mqtt_pass"))
    password.setEchoMode(QLineEdit.EchoMode.Password)
    password.setPlaceholderText(tr("login_password"))
    password.setAccessibleName(tr("login_password"))
    login = QHBoxLayout()
    login.setSpacing(8)
    login.addWidget(user, 1)
    login.addWidget(password, 1)
    client = QLineEdit(n.get("nerd_mqtt_client"))
    client.setPlaceholderText(events.default_client_id())
    client.setAccessibleName(tr("nerd_mqtt_client"))
    prefix = QLineEdit(n.get("nerd_mqtt_prefix"))
    prefix.setPlaceholderText(events.DEFAULT_PREFIX)
    prefix.setAccessibleName(tr("nerd_mqtt_prefix"))
    ha = ToggleSwitch(n.flag("nerd_mqtt_ha"))
    ha.setAccessibleName(tr("nerd_mqtt_ha"))
    commands = ToggleSwitch(n.flag("nerd_mqtt_commands"))
    commands.setAccessibleName(tr("nerd_mqtt_commands"))

    def mqtt_now() -> events.Config:
        return events.Config(mqtt_host=host.text().strip(), mqtt_port=port.value(), mqtt_tls=tls.isChecked(),
                             mqtt_user=user.text().strip(), mqtt_pass=password.text(),
                             client_id=client.text().strip() or events.default_client_id(),
                             prefix=events.clean_prefix(prefix.text()), ha=ha.isChecked(),
                             commands=commands.isChecked())

    def mqtt_preview() -> Check | None:
        if not mqtt_on.isChecked():
            return Check(INFO, "nerd_ck_events_off")
        return None if host.text().strip() else Check(FAIL, "nerd_ck_mqtt_nohost")

    def mqtt_job() -> Any:
        if not mqtt_on.isChecked() or not host.text().strip():
            return None
        cfg = mqtt_now()
        return lambda: events.check_mqtt(cfg)
    mqtt_line = CheckLine(mqtt_job, tr("nerd_card_mqtt"), test=True, preview=mqtt_preview)
    lines.append(mqtt_line)
    shown = [c.row(tr("nerd_mqtt_host"), host, search="MQTT broker host address server"),
             c.row(tr("nerd_remote_port"), port, tr("nerd_mqtt_port_hint"), search="MQTT port 1883 8883"),
             c.row(tr("nerd_mqtt_tls"), tls, search="TLS SSL encrypted 8883"),
             c.row(tr("nerd_mqtt_login"), login, tr("nerd_mqtt_login_hint"), stretch_control=True,
                   search="MQTT user name password login"),
             c.row(tr("nerd_mqtt_client"), client, search="MQTT client id"),
             c.row(tr("nerd_mqtt_prefix"), prefix, tr("nerd_mqtt_prefix_hint"), search="MQTT topic prefix"),
             c.row(tr("nerd_mqtt_commands"), commands, tr("nerd_mqtt_commands_hint"),
                   search="MQTT commands control Home Assistant button volume favorite channel play pause"),
             c.row(tr("nerd_mqtt_ha"), ha, tr("nerd_mqtt_ha_hint"),
                   search="Home Assistant discovery sensor device", below=mqtt_line)]
    c.dependent_rows(mqtt_row, shown, mqtt_on.isChecked, mqtt_on.toggled)
    for sig in (mqtt_on.toggled, host.textChanged, port.valueChanged, tls.toggled, user.textChanged,
                password.textChanged, client.textChanged, prefix.textChanged, ha.toggled, commands.toggled):
        sig.connect(mqtt_line.changed)
    c.note(tr("nerd_applies_hooks"))

    def values() -> dict[str, str]:
        return {"nerd_hooks": flag(hooks_on), "nerd_hooks_urls": urls.toPlainText().strip(),
                "nerd_hooks_header": header.text().strip(), "nerd_mqtt": flag(mqtt_on),
                "nerd_mqtt_host": host.text().strip(), "nerd_mqtt_port": str(port.value()),
                "nerd_mqtt_tls": flag(tls), "nerd_mqtt_user": user.text().strip(),
                "nerd_mqtt_pass": password.text(), "nerd_mqtt_client": client.text().strip(),
                "nerd_mqtt_prefix": prefix.text().strip(), "nerd_mqtt_ha": flag(ha),
                "nerd_mqtt_commands": flag(commands)}
    return values


class _OnShow(QWidget):
    """Runs *fn* each time *target* is shown (the list's counts, fresh)."""

    def __init__(self, target: QWidget, fn: Callable[[], None]) -> None:
        super().__init__(target)
        self.hide()
        self._fn = fn

    def eventFilter(self, obj, event) -> bool:        # noqa: N802 - Qt hook
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.Show:
            self._fn()
        return False


class HealthList(QWidget):
    """Stream health's worst channels: a dot in the colour of how each is
    doing, its name, its numbers - or a line saying nothing is recorded."""

    def __init__(self) -> None:
        super().__init__()
        self._col = QVBoxLayout(self)
        self._col.setContentsMargins(0, 0, 0, 0)
        self._col.setSpacing(8)
        self.rows: list[tuple[str, str]] = []     # (name, numbers) shown

    def fill(self, worst: list[tuple[str, dict]]) -> None:
        import html

        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel

        from ..core import health
        from .dialogs import health_secs
        from .theme import P
        while self._col.count():
            item = self._col.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self.rows = []
        if not worst:
            empty = QLabel(tr("nerd_health_empty"))
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color:{P['muted']}; font-size:12px;")
            self._col.addWidget(empty)
            return
        head = QLabel(tr("nerd_health_worst"))
        head.setStyleSheet(f"color:{P['text']}; font-weight:650;")
        self._col.addWidget(head)
        for key, e in worst:
            name = str(e.get("name") or key)
            starts, fails, drops = health.counts(e)
            numbers = tr("nerd_health_line", fails=fails, starts=starts,
                         avg=health_secs(health.average(e)), drops=drops)
            dot = P.get(health.grade(e) or "muted", P["muted"])
            line = QLabel(f"<span style='color:{dot}'>●</span>&nbsp;"
                          f"<span style='color:{P['text']}; font-weight:600'>{html.escape(name)}</span><br>"
                          f"<span style='color:{P['text2']}; font-size:12px'>{html.escape(numbers)}</span>")
            line.setTextFormat(Qt.TextFormat.RichText)
            line.setWordWrap(True)
            self._col.addWidget(line)
            self.rows.append((name, numbers))


class InUseList(QWidget):
    """In use now: the account's connections and each box's tuners, a line
    each - ("head" | "item" | "note", text)."""

    def __init__(self) -> None:
        super().__init__()
        self._col = QVBoxLayout(self)
        self._col.setContentsMargins(0, 0, 0, 0)
        self._col.setSpacing(6)
        self.lines: list[tuple[str, str]] = []

    def fill(self, lines: list[tuple[str, str]]) -> None:
        from PyQt6.QtWidgets import QLabel

        from .theme import P
        while self._col.count():
            item = self._col.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self.lines = list(lines)
        style = {"head": f"color:{P['text']}; font-weight:600;",
                 "item": f"color:{P['text2']}; font-size:12px;",
                 "note": f"color:{P['muted']}; font-size:12px;"}
        for kind, text in self.lines:
            label = QLabel(text)
            label.setWordWrap(True)
            label.setStyleSheet(style.get(kind, style["item"]))
            self._col.addWidget(label)


def _how_block(items: list[tuple[str, str]]) -> QWidget:
    """How Nerd works, as small tiles two by two: a mark in Nerd's colour,
    a few words, what they mean - read at a glance, not as a wall of text.
    The tile about the checks shows the marks themselves."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QGridLayout, QLabel

    from .settings_ui import page_icon
    from .theme import P
    nerd_col = QColor(P.get("nerd", P["accent"]))
    tint = f"rgba({nerd_col.red()},{nerd_col.green()},{nerd_col.blue()},0.09)"
    edge = f"rgba({nerd_col.red()},{nerd_col.green()},{nerd_col.blue()},0.22)"
    marks = {"nerd_how_saved_t": "trakt", "nerd_how_alone_t": "knobs", "nerd_how_pages_t": "channels"}
    box = QWidget()
    grid = QGridLayout(box)
    grid.setContentsMargins(0, 4, 0, 4)
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(10)
    for i, (title, body) in enumerate(items):
        tile = QFrame()
        tile.setObjectName("NerdHowTile")
        tile.setStyleSheet(f"QFrame#NerdHowTile {{ background:{tint}; border:1px solid {edge}; border-radius:12px; }}"
                           " QFrame#NerdHowTile QLabel { background: transparent; border: none; }")
        col = QVBoxLayout(tile)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        if title == "nerd_how_checks_t":
            mark = QLabel(f"<span style='color:{P.get('ok', P['text'])}'>✓</span>&nbsp;"
                          f"<span style='color:{P.get('warn', P['text'])}'>!</span>&nbsp;"
                          f"<span style='color:{P['error']}'>✕</span>")
            mark.setTextFormat(Qt.TextFormat.RichText)
            mark.setStyleSheet("font-size:15px; font-weight:800;")
        else:
            mark = QLabel()
            mark.setPixmap(page_icon(marks.get(title, "nerd"), lambda k, sz, c: _blank(sz), 18,
                                     tint=nerd_col.name()).pixmap(18, 18))
        name = QLabel(tr(title))
        name.setStyleSheet(f"color:{P['text']}; font-weight:650;")
        head.addWidget(mark)
        head.addWidget(name, 1)
        text = QLabel(tr(body))
        text.setWordWrap(True)
        text.setStyleSheet(f"color:{P['text2']}; font-size:12px;")
        col.addLayout(head)
        col.addWidget(text)
        col.addStretch(1)
        grid.addWidget(tile, i // 2, i % 2)
    grid.setColumnStretch(0, 1)
    grid.setColumnStretch(1, 1)
    return box


def _blank(size: int):
    from PyQt6.QtGui import QPixmap
    pm = QPixmap(size, size)
    pm.fill(Qt_transparent())
    return pm


def Qt_transparent():  # noqa: N802 - a colour, named as Qt names it
    from PyQt6.QtCore import Qt
    return Qt.GlobalColor.transparent


def _fitted(*widgets: QWidget) -> QWidget:
    """Buttons side by side at the width they need: a row's control column
    is as wide as a dropdown, and two buttons squeezed into it cut their
    words off."""
    box = QWidget()
    box.setLayout(_hbox(*widgets))
    box.layout().setContentsMargins(0, 0, 0, 0)
    box.setFixedWidth(box.sizeHint().width())
    return box


def _hbox(*widgets: QWidget) -> QHBoxLayout:
    h = QHBoxLayout()
    h.setSpacing(8)
    for w in widgets:
        h.addWidget(w)
    h.addStretch(1)
    return h


def video_path_chip() -> tuple[QLabel, QLabel | None]:
    """How the player draws its picture as a small status chip - green on
    its own thread, amber on the window's - with the reason, if there is
    one, as a line under the row rather than a long chip."""
    from PyQt6.QtCore import Qt

    from ..core import video_mode
    from .theme import P, tinted
    own = video_mode.mode() == video_mode.THREAD or video_mode.pending()
    short = tr("video_path_thread") if own else tr("video_path_window")
    # The window's thread as a Mac's default is how it should be: neutral.
    usual = not own and video_mode.why() == video_mode.MAC_DEFAULT
    tone = P["ok"] if own else P["muted"] if usual else P["warn"]
    wash, _ink = tinted(tone, P["pane"], 0.16, P["text"])
    chip = QLabel(f"<span style='color:{tone}'>\u25cf</span>&nbsp;&nbsp;{short}")
    chip.setTextFormat(Qt.TextFormat.RichText)
    chip.setStyleSheet(f"background:{wash}; color:{P['text']}; font-size:12px;"
                       f" font-weight:600; border-radius:11px; padding:0 12px;")
    # A radius over half the height is drawn square: the height is set.
    chip.setFixedSize(chip.sizeHint().width(), 24)
    chip.setAccessibleName(video_path_text())
    full = video_path_text()
    why = None
    if full != short:
        why = QLabel(full)
        why.setObjectName("SettingsHint")
        why.setWordWrap(True)
        why.setStyleSheet("font-size:12px;")
    return chip, why


def video_path_text() -> str:
    """How the player draws its picture, in the user's words."""
    from ..core import video_mode
    why = video_mode.why()
    if video_mode.mode() == video_mode.THREAD:
        return tr("video_path_thread")
    if video_mode.pending():
        return tr("video_path_pending")
    if why.startswith("fallback: "):
        return tr("video_path_fallback", reason=why[len("fallback: "):])
    if why.startswith("switched off"):
        return tr("video_path_off")
    if why == video_mode.MAC_DEFAULT:
        return tr("video_path_mac_default")
    return tr("video_path_window")


def diagnostics(settings: Any) -> str:
    """What a bug report needs, without a single secret: versions - the
    libmpv that plays among them -, what decodes the picture now and
    Sharpen when it is on, the system, which Nerd options are set (their
    names, and values only where they cannot carry a login)."""
    from .. import __version__
    lines = [f"dopeIPTV {__version__}", f"Python {platform.python_version()} on {platform.platform()}",
             f"Frozen: {bool(getattr(sys, 'frozen', False))}"]
    try:
        from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR, qVersion

        from ..core.report import qt_line
        lines.append(qt_line(qVersion(), QT_VERSION_STR, PYQT_VERSION_STR))
    except ImportError:
        pass
    api = None
    try:
        import mpv
        api = getattr(mpv, "MPV_VERSION", None)
        lines.append(f"python-mpv: {getattr(mpv, '__version__', '?')}")
    except Exception as e:
        lines.append(f"libmpv: not loaded ({type(e).__name__})")
    # The libmpv that plays, what decodes the picture now, Sharpen when it
    # is on (core/player_info: read from the player's core, nothing set).
    from ..core import host_libs, player_info, video_mode
    lines += player_info.lines(api=api)
    lines.append(video_mode.line())
    if host_libs.line():
        lines.append(host_libs.line())
    n = nerd.Nerd(settings)
    lines.append(f"Nerd: {'on' if n.on else 'off'}")
    safe = {"nerd_ip_family", "nerd_net_timeout", "nerd_reconnect_max", "nerd_spdif", "nerd_video_sync",
            "nerd_interpolation", "nerd_probe", "nerd_demux_max_mb", "nerd_log_level", "nerd_vpn_guard",
            "nerd_vpn_lan", "nerd_proxy_player", "nerd_failover", "nerd_health", "nerd_remote", "nerd_share",
            "nerd_remote_lan", "nerd_remote_port", "nerd_hls_quality", "nerd_hls_max_kbps",
            "nerd_hooks", "nerd_mqtt", "nerd_mqtt_port", "nerd_mqtt_tls", "nerd_mqtt_ha",
            "nerd_dns", "nerd_dns_fallback", "nerd_low_latency", "nerd_mqtt_commands"}
    for key in sorted(safe):
        v = n.get(key)
        if v:
            lines.append(f"  {key} = {v}")
    for key in ("nerd_user_agent", "nerd_referer", "nerd_headers", "nerd_proxy", "nerd_mpv_options",
                "nerd_mpv_config_dir", "nerd_shaders", "nerd_vpn_iface", "nerd_hooks_urls",
                "nerd_hooks_header", "nerd_mqtt_host", "nerd_mqtt_user", "nerd_mqtt_pass", "nerd_dns_url"):
        if n.get(key):
            lines.append(f"  {key} = (set)")
    up = nerd.vpn_interfaces()
    lines.append(f"VPN interfaces up: {', '.join(up) if up else 'none'}")
    if n.on and n.flag("nerd_log_file"):
        lines.append("Log file: on (rotating, in the app's log folder)")
    # Where the memory goes (core/mem_report.py): the process, the window's
    # caches, the largest libraries, what malloc only held.
    from ..core import mem_report
    lines += mem_report.lines(_window_memory())
    return "\n".join(lines)


def _mib(value: Any) -> str:
    try:
        return f"{int(value) / (1024 * 1024):.0f} MB"
    except (TypeError, ValueError):
        return "?"


def _window_memory() -> list[tuple[str, str]]:
    """What the window holds of its memory: mpv's cache now and the most it
    may hold, the pictures its loaders keep, Python's blocks."""
    try:
        from PyQt6.QtWidgets import QApplication
        win = next((w for w in QApplication.topLevelWidgets()
                    if hasattr(w, "logos") and hasattr(w, "player")), None)
    except Exception:
        win = None
    if win is None:
        return []
    out: list[tuple[str, str]] = []
    m = getattr(getattr(getattr(win, "player", None), "video", None), "mpv", None)
    if m is not None:
        try:
            state = m.demuxer_cache_state or {}
            out.append(("mpv's cache", f"{_mib(state.get('total-bytes'))} held "
                        f"({_mib(state.get('fw-bytes'))} ahead), at most "
                        f"{_mib(m.demuxer_max_bytes)} ahead and {_mib(m.demuxer_max_back_bytes)} behind"))
        except Exception:
            pass
    held = [int(getattr(getattr(win, name, None), "_cache_bytes", 0) or 0)
            for name in ("logos", "poster_art", "_sp_art_loader")]
    out.append(("pictures held", _mib(sum(held))))
    out.append(("Python's blocks", f"{sys.getallocatedblocks():,}"))
    return out
