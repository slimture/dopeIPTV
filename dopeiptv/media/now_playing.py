"""Now playing, in the picture's place while what plays is sound alone -
one's own music, a radio station, a stream with no picture (issue: the
black box). ``NowPlayingCard`` draws it: the cover (a station's logo fitted
on a tile), the song, its artist and album - or the station and what it
says is on -, the song that comes next, and the words where the song has
them, the line sung now brought forward as it plays. Docked it lies along
the box, cover beside the words; full screen the cover above them.

The card itself takes no focus. The artist, playlist and queue controls
on a song take their own input, leaving the rest of the picture to the
player (pause, full screen). It repaints only when what it shows changes - the line
sung, not the clock - because the picture's own thread draws what floats
over the video again each time it does (media/video_thread._Overlays).
``NowPlayingMixin`` is the player's side: shown with ``set_now_playing``,
kept over the picture, gone with Stop.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import QPoint, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPixmap, QRegion
from PyQt6.QtWidgets import QWidget

from ..core.log import log
from ..core.lyrics import Lyrics
from ..i18n import tr
from ..ui.theme import P, tinted
from .song_controls import SongControls
from .song_queue import SongRow


@dataclass
class NowPlaying:
    """What the card shows. *art*: the cover or logo (None: the title's
    letter); *logo*: it is a logo, fitted rather than covering; *lines*:
    the muted lines under the title (artist, album or station); *coming*:
    what comes next ("" none); *words*: the song's lyrics."""
    title: str
    lines: list[str] = field(default_factory=list)
    art: QPixmap | None = None
    logo: bool = False
    coming: str = ""
    words: Lyrics | None = None
    following: tuple[str, ...] = ()
    music: bool = False
    song_key: str = ""
    songs: tuple[SongRow, ...] = ()
    favorites: frozenset[str] = frozenset()
    #: Whether the song can be starred and put in a playlist here (a song
    #: of another computer's library cannot).
    stars: bool = True


def _font(size: float, bold: bool = False) -> QFont:
    f = QFont()
    f.setPixelSize(max(9, int(size)))
    f.setBold(bold)
    return f


def _elided(text: str, font: QFont, width: int) -> str:
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(0, width))


class NowPlayingCard(QWidget):
    """The card. ``show_for`` with what plays, ``set_time`` as it plays."""

    #: Under this height the words take no room of their own.
    WORDS_FROM = 150

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._np: NowPlaying | None = None
        self._line = -1
        self._scaled: tuple | None = None
        self._tint: QColor | None = None
        self._tint_key = 0
        self.controls: SongControls | None = None
        self.visual = QRect()
        self.hide()

    @property
    def showing(self) -> NowPlaying | None:
        return self._np

    def show_for(self, np: NowPlaying | None) -> None:
        self._np = np
        pm = np.art if np and np.music else None
        key = pm.cacheKey() if pm and not pm.isNull() else 0
        if key != self._tint_key:
            self._tint_key = key
            self._tint = (pm.scaled(1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
                          .toImage().pixelColor(0, 0) if key and pm else None)
        self._line = -1
        self._scaled = None
        if self.controls is not None:
            self.controls.hide()
        if np is None:
            self.hide()
            return
        words = [np.title, *np.lines]
        if np.coming:
            words.append(tr("np_next", title=np.coming))
        self.setAccessibleName(" - ".join(w for w in words if w))
        self.update()

    def set_time(self, seconds: float) -> None:
        """The song's time: the line sung now, repainted only when it changes."""
        np = self._np
        if np is None or np.words is None or not np.words.timed:
            return
        line = np.words.at(seconds)
        if line != self._line:
            self._line = line
            if self.controls and self.controls.expanded:
                self.controls.highlight(line)
                return
            self.update()

    # -- drawing ---------------------------------------------------------------------------

    def _colours(self) -> tuple[QColor, QColor, QColor, QColor]:
        bg = QColor(P.get("pane") or P.get("bg") or "#101014")
        top = QColor(tinted(P.get("accent") or "#4C8DFF", P.get("pane") or "#101014", 0.10,
                            P.get("text") or "#ffffff")[0])
        if self._tint is not None:
            top = QColor(tinted(self._tint.name(), bg.name(), 0.28, P["text"])[0])
        return bg, top, QColor(P.get("text") or "#ffffff"), QColor(P.get("text2") or "#aaaaaa")

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        p = QPainter(self)
        try:
            if not self.visual.isEmpty():
                # The threaded overlay is rendered to an ARGB image, the
                # ordinary surface through Qt. Leave the same opening on both.
                p.setClipRegion(self.mask())
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            bg, top, text, muted = self._colours()
            grad = QLinearGradient(0, 0, 0, self.height())
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, bg)
            p.fillRect(self.rect(), grad)
            np = self._np
            if np is None:
                return
            if self.width() > 1.6 * self.height() or self.height() < 260:
                self._paint_side(p, np, text, muted)
            else:
                self._paint_stacked(p, np, text, muted)
        except Exception as e:
            log.debug("now playing not drawn: %s", e)
        finally:
            p.end()

    def _art(self, p: QPainter, np: NowPlaying, box: QRectF) -> None:
        if not self.visual.isEmpty():
            return
        radius = max(6.0, box.width() * 0.04)
        path = QPainterPath()
        path.addRoundedRect(box, radius, radius)
        p.save()
        p.setClipPath(path)
        tile = QColor(P.get("input") or "#22222a")
        p.fillPath(path, tile)
        pm = np.art
        if pm is not None and not pm.isNull():
            ratio = self.devicePixelRatioF()
            want = (int(box.width() * ratio), int(box.height() * ratio), np.logo, pm.cacheKey())
            if self._scaled is None or self._scaled[0] != want:
                mode = (Qt.AspectRatioMode.KeepAspectRatio if np.logo
                        else Qt.AspectRatioMode.KeepAspectRatioByExpanding)
                inner = 0.78 if np.logo else 1.0
                scaled = pm.scaled(int(want[0] * inner), int(want[1] * inner), mode,
                                   Qt.TransformationMode.SmoothTransformation)
                scaled.setDevicePixelRatio(ratio)
                self._scaled = (want, scaled)
            scaled = self._scaled[1]
            w, h = scaled.width() / ratio, scaled.height() / ratio
            p.drawPixmap(QRectF(box.center().x() - w / 2, box.center().y() - h / 2, w, h),
                         scaled, QRectF(scaled.rect()))
        else:
            p.setPen(QColor(P.get("text2") or "#aaaaaa"))
            p.setFont(_font(box.height() * 0.42, True))
            letter = (np.title.strip()[:1] or "♪").upper()
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), letter)
        p.restore()

    def _side_art(self) -> QRectF:
        w, h = self.width(), self.height()
        pad = max(12, int(h * 0.09))
        side = h - 2 * pad
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        return QRectF(w - pad - side if rtl else pad, pad, side, side)

    def _paint_side(self, p: QPainter, np: NowPlaying, text: QColor, muted: QColor) -> None:
        w, h = self.width(), self.height()
        art = self._side_art()
        pad = int(art.top())
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self._art(p, np, art)
        left = pad if rtl else art.right() + pad
        right = art.left() - pad if rtl else w - pad
        width = int(right - left)
        if width < 60:
            return
        align = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        title_f = _font(min(26, max(15, h * 0.11)), True)
        line_f = _font(min(17, max(12, h * 0.072)))
        small_f = _font(min(14, max(11, h * 0.062)))
        y = float(pad)
        words = np.words if np.words and h >= self.WORDS_FROM else None
        p.setPen(text)
        p.setFont(title_f)
        th = QFontMetrics(title_f).height()
        p.drawText(QRect(int(left), int(y), width, th), int(align | Qt.AlignmentFlag.AlignVCenter),
                   _elided(np.title, title_f, width))
        y += th + 4
        p.setPen(muted)
        p.setFont(line_f)
        lh = QFontMetrics(line_f).height()
        if np.music and h > 125:
            y += 33
        for line in (np.lines[1:2] if np.music and h > 125 else np.lines[:2]):
            if not line:
                continue
            p.drawText(QRect(int(left), int(y), width, lh),
                       int(align | Qt.AlignmentFlag.AlignVCenter), _elided(line, line_f, width))
            y += lh + 2
        bottom = h - pad
        if np.coming:
            sh = QFontMetrics(small_f).height()
            p.setFont(small_f)
            p.setPen(muted)
            p.drawText(QRect(int(left), int(bottom - sh), width, sh),
                       int(align | Qt.AlignmentFlag.AlignVCenter),
                       _elided(tr("np_next", title=np.coming), small_f, width))
            bottom -= sh + 6
        if words:
            self._paint_words(p, words, QRectF(left, y + 8, width, max(0.0, bottom - y - 8)),
                              line_f, text, muted, align)

    def full_song(self) -> bool:
        return self.width() >= 260 and self.height() >= 440 and self.width() <= 1.6 * self.height()

    def _stack(self, np):
        w, h = self.width(), self.height()
        frac = (0.34 if np.words else 0.43) if np.music else (0.42 if np.words else 0.52)
        side = min(w * (0.42 if np.logo else 0.72), h * frac)
        art = QRectF((w - side) / 2, h * (0.10 if np.logo else 0.06), side, side)
        if np.music and self.full_song():
            if self.controls and self.controls.compact(np):
                side = min(w * 0.76, h * 0.55, h - 280)
                top = max(h * 0.035, (h - side - 260) / 2)
            else:
                side = min(w * 0.7, h * 0.35, h - 323)
                top = h * 0.035
            art = QRectF((w - side) / 2, top, side, side)
        title_f = _font(min(36, max(18, h * 0.04)), True)
        bottom = self.visual.bottom() if not self.visual.isEmpty() else art.bottom()
        y = int(bottom + h * 0.025)
        return art, title_f, y, QFontMetrics(title_f).height()

    def place_visual(self, enabled: bool) -> None:
        """Use the cover slot, widening it when the player is stacked."""
        rect = QRect()
        w, h = self.width(), self.height()
        if enabled and self.showing and self.showing.music and w >= 140 and h > 125:
            side = w > 1.6 * h or h < 260
            box = self._side_art() if side else self._stack(self.showing)[0]
            width = min(box.width() if side else w * .9, box.height() * 16 / 9)
            rect = QRect(0, 0, int(width), int(width * 9 / 16))
            rect.moveCenter(box.center().toPoint())
            if not side and not (self.full_song() and self.controls and self.controls.compact(self.showing)):
                rect.moveTop(round(box.top()))
        if rect != self.visual:
            self.visual = rect
            self.update()
        if rect.isEmpty():
            if not self.mask().isEmpty():
                self.clearMask()
        else:
            self.setMask(QRegion(self.rect()).subtracted(QRegion(rect)))

    def place_controls(self, player) -> None:
        np = self.showing
        w, h = self.width(), self.height()
        if not np or not np.music or h <= 125 or w < 140:
            self.place_visual(False)
            if self.controls:
                self.controls.hide()
            return
        if self.controls is None:
            self.controls = SongControls(self.parentWidget(), player._settings)
            self.controls.layout_changed.connect(player._np_place)
            self.controls.layout_changed.connect(self.update)
            self.controls.requested.connect(player.music_requested)
            self.controls.prev.clicked.connect(player.prev_btn.click)
            self.controls.next.clicked.connect(player.next_btn.click)
            self.controls.pause.clicked.connect(player.pause_btn.click)
            self.controls.seek.seek_requested.connect(player._do_seek)
            self.controls.seek.set_tip_host(player._seek_tip_host)
        elif self.controls.parentWidget() is not self.parentWidget():
            self.controls.setParent(self.parentWidget())
        self.place_visual(getattr(player, "_vis_now", (False,))[0])
        side = w > 1.6 * h or h < 260
        if side:
            pad = max(12, int(h * 0.09))
            y = pad + QFontMetrics(_font(min(26, max(15, h * 0.11)), True)).height() + 4
            rect = QRect(h, y, w - h - pad, 30)
        else:
            _, _, y, th = self._stack(np)
            margin = max(14, int(w * 0.06), (w - 640) // 2)
            rect = QRect(margin, y + th + 6, w - 2 * margin, h - y - th - 24)
        self.controls.place(self, rect, P)
        self.controls.paused(bool(getattr(player, "_paused", False)))

    def _paint_stacked(self, p: QPainter, np: NowPlaying, text: QColor, muted: QColor) -> None:
        w, h = self.width(), self.height()
        words = np.words if np.words else None
        art, title_f, y, th = self._stack(np)
        self._art(p, np, art)
        width = int(w * 0.8)
        left = (w - width) // 2
        center = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
        line_f = _font(min(18 if np.music else 26, max(14, h * 0.028)))
        p.setPen(text)
        p.setFont(title_f)
        p.drawText(QRect(left, int(y), width, th), int(center), _elided(np.title, title_f, width))
        if np.music and self.full_song():
            return  # the interactive song panel owns the remaining space
        y += th + 6
        p.setPen(muted)
        p.setFont(line_f)
        lh = QFontMetrics(line_f).height()
        if np.music:
            y += 32
        shown = " · ".join(x for x in (np.lines[1:2] if np.music else np.lines[:2]) if x)
        if shown:
            p.drawText(QRect(left, int(y), width, lh), int(center), _elided(shown, line_f, width))
            y += lh + 4
        bottom = h - h * 0.05
        if np.music:
            if words:
                y += 45
                self._paint_words(p, words, QRectF(left, y, width, max(0, bottom - y)),
                                  line_f, text, muted, Qt.AlignmentFlag.AlignHCenter)
            return
        if np.coming and bottom - y >= lh:
            p.drawText(QRect(left, int(bottom - lh), width, lh), int(center),
                       _elided(tr("np_next", title=np.coming), line_f, width))
            bottom -= lh + 8
        if words:
            self._paint_words(p, words, QRectF(left, y + h * 0.02, width,
                                               max(0.0, bottom - y - h * 0.02)),
                              line_f, text, muted, Qt.AlignmentFlag.AlignHCenter)

    def _paint_words(self, p: QPainter, words: Lyrics, box: QRectF, font: QFont,
                     text: QColor, muted: QColor, align) -> None:
        lh = QFontMetrics(font).height() + 4
        rows = int(box.height() // lh)
        if rows < 1:
            return
        lines = words.lines
        if words.timed:
            now = max(0, self._line)
            first = max(0, min(now - rows // 3, len(lines) - rows))
        else:
            now, first = -1, 0
        y = box.top()
        bold = QFont(font)
        bold.setBold(True)
        for i in range(first, min(len(lines), first + rows)):
            line = lines[i][1]
            current = words.timed and i == self._line
            p.setPen(text if current or not words.timed else muted)
            p.setFont(bold if current else font)
            p.drawText(QRect(int(box.left()), int(y), int(box.width()), lh),
                       int(align | Qt.AlignmentFlag.AlignVCenter),
                       _elided(line, bold if current else font, int(box.width())))
            y += lh


class NowPlayingMixin:
    """The player's side: the card over the picture, under every control -
    over the docked video, or over the pop-out's mirror while the picture is
    there (full screen on macOS is the pop-out's: ``_np_follow``)."""

    _np_card: NowPlayingCard | None = None
    #: The pop-out window while the picture is shown there, else None.
    _np_host: QWidget | None = None

    def set_now_playing(self, np: NowPlaying | None) -> None:
        """What plays when it is sound alone (None: the picture again)."""
        card = self._np_card
        if np is None:
            if card is not None:
                card.show_for(None)
                self._song_bar(False)
            return
        if card is None:
            card = self._np_card = NowPlayingCard(self._np_host or self)
        card.show_for(np)
        self._np_place()
        card.show()

    def _np_follow(self, host: QWidget | None) -> None:
        """(media/popout_mirror.py) The picture moved into the pop-out window
        *host*, or back to the docked player (None): the card goes with it,
        as the loading indicator and the bars do - left behind, it lay under
        the docked placeholder and the pop-out showed black for sound."""
        self._np_host = host
        card = self._np_card
        if card is None:
            return
        card.setParent(host or self)         # hidden by the move
        if card.controls is not None:
            # Even a stopped song must leave the pop-out before it closes.
            card.controls.setParent(host or self)
        self._np_place()

    def _np_picture_seen(self) -> None:
        """(media/audio_only.py) the player found a picture in what plays: the card
        goes, whatever put it up - cover art is no picture, so one's own
        song never comes here."""
        card = self._np_card
        if card is not None and card.showing is not None:
            if card.showing.music and getattr(self, "_vis_now", (False,))[0]:
                return
            card.show_for(None)
            self._song_bar(False)
            log.info("now playing: a picture after all - shown")

    def now_playing(self) -> NowPlaying | None:
        card = self._np_card
        return card.showing if card is not None and not card.isHidden() else None

    def _np_place(self) -> None:
        """Over the surface that shows the picture now - the docked video, or
        the mirror in the pop-out window - and as large."""
        card = self._np_card
        if card is None or card.showing is None:
            return
        par = card.parentWidget()
        surf = getattr(self, "_ov_surface", None) or self.video
        if par is None or surf is None:
            return
        if surf is not par and not par.isAncestorOf(surf):
            return          # mid-move into the pop-out: placed once there
        tl = QPoint(0, 0) if surf is par else surf.mapTo(par, QPoint(0, 0))
        card.setGeometry(QRect(tl, surf.size()))
        # Over the picture, under everything that floats over it: the
        # centre button, the loading indicator, the bars, full screen's.
        holder = surf
        while holder.parentWidget() is not None and holder.parentWidget() is not par:
            holder = holder.parentWidget()
        kids = [w for w in par.children() if isinstance(w, QWidget)]
        try:
            after = kids[kids.index(holder) + 1:]
        except ValueError:
            after = []
        card.place_controls(self)
        self._np_visual_margins()
        full = bool(card.showing.music and card.full_song())
        self._song_bar(full)
        if card.showing.music:
            self.center_btn.hide()
        if full:
            self._hide_seek_overlay(force=True)
        above = next((w for w in after if w is not card and w is not card.controls), None)
        if above is not None:
            card.stackUnder(above)
            if card.controls is not None:
                card.controls.stackUnder(above)
        else:
            card.raise_()
            if card.controls is not None:
                card.controls.raise_()
        if card.isHidden():
            card.show()

    def _np_visual_margins(self, *, loaded: bool = False) -> None:
        """Fit the player's drawing in the cover opening, for this song alone.

        A new file resets the player's file-local options, even on gapless advance.
        No filter rebuild on resize or when expanding the queue.
        """
        card = self._np_card
        if loaded:
            self._visual_fit = None
        if not card or not card.showing or not card.showing.music:
            return
        r = card.visual
        w, h = card.width(), card.height()
        fit = None if r.isEmpty() else (r.x() / w, (w - r.x() - r.width()) / w,
                                        r.y() / h, (h - r.y() - r.height()) / h)
        if fit == getattr(self, "_visual_fit", None):
            return
        m = self.video.mpv
        try:
            if m is None or not self.current_url or m.path != self.current_url:
                return
            for edge, ratio in zip(("left", "right", "top", "bottom"), fit or (0, 0, 0, 0), strict=True):
                m.file_local["video-margin-ratio-" + edge] = ratio
            self._visual_fit = fit
        except Exception as e:
            log.debug("music visualiser layout: %s", e)
            card.place_visual(False)

    def _song_bar(self, full: bool) -> None:
        card = self._np_card
        music = bool(card and card.showing and card.showing.music)
        mode = (full, music or full)
        if getattr(self, "_song_mode", (False, False)) == mode:
            return
        self._song_mode = mode
        self._song_transport = full
        self._relayout_controls()

    def _np_tick(self, seconds, duration=None) -> None:
        card = self._np_card
        if card is not None and not card.isHidden():
            try:
                card.set_time(float(seconds or 0.0))
                if card.showing and card.showing.music and card.controls:
                    card.controls.position(seconds, duration)
            except (TypeError, ValueError):
                pass
