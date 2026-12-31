"""Building the window's detail column (MainWindow mixin, the base of
ui/mw_build.py's ``_BuildMixin``): the pane and its focus-mode strip
(``_build_detail_pane``), the cast card in the video's place
(``_build_cast_card``), the docked player and what the window hears from it
(``_build_player``), the info column under the video that scrolls
(``_build_info_column``), the poster with the plain form's words, a film's
form (ui/detail_media.py) and a channel's card (ui/detail_channel.py)
(``_build_detail_header``), and a channel's programmes
(``_build_detail_lists``). main_window.py's ``_build_ui`` calls them in the
order they were always made.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QToolButton, QVBoxLayout, QWidget,
)

from ..i18n import tr
from . import a11y
from ..media.embedded import EmbeddedPlayer
from ..media.players import embedded_playback_supported
from .cast_card import CastCard
from .detail_channel import ChannelCard, ProgrammeList
from .detail_media import MediaDetail
from .player_resize import PlayerResizeHandle
from .theme import P


class _BuildDetailMixin:
    """MainWindow mixin: the detail column's parts of ``_build_ui``."""
    def _build_detail_pane(self) -> tuple[QWidget, QVBoxLayout]:
        # Detail panel
        det = QWidget(objectName="DetailPane")
        dl = QVBoxLayout(det)
        dl.setContentsMargins(20, 22, 20, 18)
        dl.setSpacing(12)

        # "Focus mode" reopen strip: a slim full-height arrow pinned to the
        # detail pane's left edge, shown only when the list is hidden, so
        # there's always an obvious way to bring the middle column back.
        # It floats over the pane (not in the layout) at x=0, so it tracks the
        # pane's left edge as the splitter moves; only its height needs a
        # refresh on window resize (see _position_reopen).
        self._reopen_btn = QToolButton(det, objectName="ReopenStrip")
        self._reopen_btn.setArrowType(Qt.ArrowType.RightArrow)
        self._reopen_btn.setToolTip(tr("tooltip_show_list"))
        self._reopen_btn.setAccessibleName(tr("tooltip_show_list"))
        self._reopen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reopen_btn.clicked.connect(lambda: self._set_focus_mode(False))
        self._reopen_btn.hide()
        return det, dl

    def _build_cast_card(self, dl: QVBoxLayout) -> None:
        # Casting takes the stream to the TV and stops local playback, which
        # leaves the player pane black with nothing anywhere saying why. For
        # as long as a cast runs the card stands in the video's place: what
        # plays on the TV, on which TV, how it goes, and every control the
        # cast has (ui/cast_card.py; mw_cast fills it, mw_cast_watch says its
        # state and gets a stuck cast going again).
        card = self.cast_bar = CastCard()
        # Its parts by the names the cast code has always used.
        self.cast_bar_title = card.title
        self.cast_bar_lbl = card.device
        self.cast_bar_back, self.cast_bar_pause = card.back, card.pause
        self.cast_bar_fwd, self.cast_bar_stop = card.forward, card.stop
        self.cast_bar_seek, self.cast_bar_time = card.seek, card.time
        self.cast_bar_live = card.live
        self.cast_bar_mute, self.cast_bar_vol = card.mute, card.vol
        self.cast_bar_tracks, self.cast_bar_ts = card.tracks, card.ts
        self.cast_bar_airplay = card.airplay
        card.mute.clicked.connect(self._toggle_cast_mute)
        # While the handle is being dragged the TV would get a message per
        # pixel; it only needs the one that says where the drag ended.
        card.vol.seek_requested.connect(lambda v: self._cast_volume(v / 100))
        card.vol.valueChanged.connect(
            lambda v: (self.cast_bar_vol.dragging or self._cast_volume(v / 100)))
        # The same timeshift the player has, for the same channels: a cast
        # channel with an archive can be paused, wound back and pointed at an
        # earlier programme exactly as it can here.
        card.ts.clicked.connect(self._cast_timeshift_menu)
        card.tracks.clicked.connect(self._cast_tracks_menu)
        # AirPlay's own way in: the AirPlay window (Apple's button) back.
        card.airplay.clicked.connect(self._cast_airplay_window)
        # The cast window on the running cast: another TV, a setting.
        card.devices.clicked.connect(self.manage_cast)
        # Pause is only shown where pausing means something (show_cast_strip).
        card.pause.clicked.connect(self._toggle_cast_pause)
        card.back.clicked.connect(lambda: self._cast_skip(-self.CAST_SKIP_S))
        card.forward.clicked.connect(lambda: self._cast_skip(self.CAST_SKIP_S))
        card.stop.clicked.connect(lambda: self._end_cast("stopped from the cast card"))
        # What the point under the cursor is, before clicking it.
        card.seek.set_time_provider(self._cast_time_at)
        card.seek.seek_requested.connect(lambda _v: self._cast_seek_released())
        card.live.clicked.connect(self._cast_go_live)
        card.action_clicked.connect(self._cast_card_action)

        # The receiver is the only thing that knows where the film is, and it
        # only says so when asked - so ask, once a second, for the whole of
        # a cast: its position, its state, and whether it is stuck.
        self._cast_tick = QTimer(self)
        self._cast_tick.setInterval(1000)
        self._cast_tick.timeout.connect(self._show_cast_progress)
        self.cast_bar.hide()
        dl.addWidget(self.cast_bar)

    def _build_player(self, dl: QVBoxLayout) -> None:
        self.player: EmbeddedPlayer | None = None
        if embedded_playback_supported():
            self.player = EmbeddedPlayer(settings=self.settings)
            self.player.hide()
            # Where a stream is from, said in the picture (media/origin_pill.py):
            # its two controls get their words when the window says whose it
            # is (mw_home_controls), and are hidden until then.
            a11y.words_later(self.player.origin_btn)
            a11y.words_later(self.player.origin_wait.leave)
            # Whose account a rewind buffer's connection is on (mw_connections).
            self.player.source_of = self._conn_player_source
            self.player.fs_btn.clicked.connect(self._toggle_player_fullscreen)
            self.player.double_clicked.connect(self._toggle_player_fullscreen)
            self.player.exit_fullscreen.connect(self._player_exit_fullscreen)
            self.player.timeshift_menu.connect(self._player_timeshift_menu)
            self.player.record_menu.connect(self._player_record_menu)
            self.rec.stop_inplayer_cb = self.player.stop_stream_record
            self.player.stop_btn.clicked.connect(lambda: self._rec_playback_stopped())
            self.player.stop_btn.clicked.connect(self._release_wake)
            self.player.stop_btn.clicked.connect(self._trakt_stop_current)
            self.player.stop_btn.clicked.connect(self._simkl_stop_current)
            self.player.playback_error.connect(self._playback_error)
            self.player.ytdl_ask = self._web_try_address
            self.player.keys_wrong.connect(self._extras_keys_wrong)
            self.player.zap.connect(self._zap)
            self.player.popout_requested.connect(self._toggle_popout)
            # The bar's cast button: the cast window on what plays, the TV
            # used last ready in it (mw_cast).
            self.player.cast_requested.connect(self.cast_playing)
            self.player.music_requested.connect(self._mu_player_action)
            self.player.popout_context_menu.connect(self._popout_context_menu)
            self.player.docked_context_menu.connect(self._docked_context_menu)
            self.player.stop_btn.clicked.connect(self._exit_popout_if_active)
            self.player.stopped.connect(self._on_player_stopped)
            self.player.stopped.connect(self._events_stopped)
            # Your statistics: the time it plays (mw_stats; it only watches).
            self.player.stopped.connect(self._stats_end)
            self.player.playback_error.connect(self._stats_end)
            self.player.paused_changed.connect(self._stats_paused_changed)
            self.player.stopped.connect(self._discord_stopped)
            self.player.stopped.connect(self._ms_stopped)
            # ListenBrainz: a song's time played (mw_listenbrainz; it only watches).
            self.player.stopped.connect(self._lb_end)
            self.player.playback_error.connect(self._lb_end)
            self.player.resume_requested.connect(self._resume_last)
            self.player.dropped.connect(self._title_dropped)
            self.player.stalled.connect(self._on_player_stalled)
            self.player.contested.connect(self._on_stream_contested)
            self.player.picture_refused.connect(
                lambda: self._show_toast(tr("picture_refused"), 8000))
            self.player.reopen_live.connect(self._reopen_live_edge)
            self.player.private_on_disk.connect(self._private_buffer_on_disk)
            self.player.first_frame.connect(self._health_frame)
            self.player.stream_info_changed.connect(self._remember_stream_info)
            # A box's signal in the stream stats, polled only while they show.
            self.player.stats_shown.connect(self._box_stats_shown)
            # Before _on_player_finished, which may start the next episode.
            self.player.finished.connect(self._events_finished)
            self.player.finished.connect(self._stats_end)
            self.player.finished.connect(self._discord_finished)
            self.player.finished.connect(self._ms_finished)
            self.player.finished.connect(self._lb_end)
            # TV mode notes what ended: after it, the note was of the next
            # episode, which TV mode then stopped as if nothing followed.
            self.player.finished.connect(self._tv_player_finished)
            self.player.finished.connect(self._on_player_finished)
            # After it: a direct hold told to the home server for what played
            # to its end (mw_home_watch) - the next episode asked for there
            # takes its place.
            self.player.finished.connect(self._hsw_finished)
            # Music beside the video (mw_side_music): the video gone - Stop,
            # or played to its end with nothing after it - the song goes
            # back into the player.
            self.player.stopped.connect(self._sm_video_stopped)
            self.player.finished.connect(self._sm_video_ended)
            self.player.next_episode.connect(self._play_next_episode)
            # Keep the poster overlay's play/pause/stop glyph in sync with the
            # player (guarded: the overlay is built later in this constructor).
            self.player.paused_changed.connect(self._on_paused_changed)
            self.player.paused_changed.connect(self._events_paused)
            self.player.paused_changed.connect(self._discord_paused)
            self.player.paused_changed.connect(self._lb_paused)
            self.player.paused_changed.connect(self._simkl_paused)
            self.player.vol.valueChanged.connect(self._events_volume)
            self.player.paused_changed.connect(self._ms_paused)
            # Under gamescope a paused picture is drawn again once a second,
            # or Steam's menu never reaches the screen over it (#51).
            self.player.paused_changed.connect(self._gamescope_paused)
            self.player.stopped.connect(self._apply_play_icon)
            self.player.finished.connect(self._apply_play_icon)
            self.player.timeshift_seek.connect(self._on_timeshift_seek)
            self.player.program_seek.connect(self._seek_program)
            self.player.track_selected.connect(self._on_track_selected)
            # Keep the player pane visible on stop - the player clears to black -
            # instead of hiding it, so the window just goes black.
            # Casting sits in the player's own options menu too, next to the
            # audio and subtitle tracks - the natural place to look for it
            # while watching. The player is handed a label and an action; it
            # does not need to know what a Chromecast is.
            # Each with its group in the menu: watching it elsewhere (the
            # default) or the technical.
            self.player.extra_options = [
                (lambda: tr("virtual_join") if self._playing_group == "virtual" and self._virtual_allowed() else "",
                 self._virtual_rejoin),
                (lambda: "" if self._playing_group == "virtual" else tr("ctx_cast_to_chromecast"),
                 self.cast_playing),
                # Multiview from the options button too, as from the right
                # click - not from the pop-out, whose picture it is.
                (lambda: "" if getattr(self, "_popout_win", None) is not None
                 or self._playing_group == "virtual" else tr("mv_add"), self._send_docked_to_multiview),
                # The film's or the episode's download, as its own menu has it.
                (self._dl_player_text, self._dl_player_do),
                (self._dl_player_cancel_text, self._dl_player_cancel)]
            # Nerd: the stream analysis of what plays (only while Nerd is
            # on - an empty label leaves the entry out).
            self.player.extra_options.append(
                (self._tsa_menu_text, self.open_ts_analysis, "technical"))
            # Where every choice in the menu is kept for good: Settings ›
            # Picture & sound (the tracks' languages, subtitles, the video),
            # last in the menu.
            self.player.settings_link = (lambda: self.settings_link_text("audio"),
                                         lambda: self.open_settings_at("audio"))
            # Subtitles from OpenSubtitles, and a subtitle loaded for a title
            # remembered for the next time it plays (mw_subtitles).
            self.player.find_subtitles = self._open_subtitle_search
            # Subtitles made here from a file's own sound (mw_whisper).
            self.player.make_subtitles = (self._whisper_player_offered,
                                          self._whisper_player_make)
            self.player.subtitle_added.connect(self._on_subtitle_added)
            # The player draws the visualiser and applies the equaliser; the
            # window owns the settings behind both.
            self.player.open_equaliser = self.open_equaliser
            self.player.vis_state = lambda: (
                self._vis_wanted(),
                self.settings.value("vis_style", "bars"))
            self.player.vis_choose = self._vis_choose
            # Now playing - the cover, the song and its words - in the
            # picture's place for sound alone, unless a visualiser is chosen
            # (mw_now_playing); one's own songs one after another without a
            # pause (media/gapless.py).
            self.player.cover_state = self._np_cover_on
            self.player.cover_choose = self._np_cover_choose
            self.player.next_song = self._np_next_song
            self.player.gapless_moved.connect(self._np_gapless_moved)
            # A stream that turns out to be sound alone (an iHeart channel
            # in an M3U) gets the visualiser too, once the player lists its tracks.
            self.player.audio_only_changed.connect(self._on_audio_only)
            # Night mode's key in the player's menu (the window's keys), and
            # one notice however it was switched (mw_shortcuts).
            self.player.night_key = self._night_key_text
            self.player.night_mode_changed.connect(self._night_mode_told)
            # The teletext viewer, in the player's menu while a channel plays.
            self.player.open_teletext = self.open_teletext
            self.player.teletext_key = self._ttx_key_text
            # Its tools: what only the window knows (mw_player_tools).
            self._player_tools_wire(self.player)
            dl.addWidget(self.player)

    def _build_info_column(self, det: QWidget, dl: QVBoxLayout) -> QVBoxLayout:
        # Everything below the video lives in ONE scroll column. This is the
        # structural guarantee that the channel logo / programme info can never
        # end up over the video: the player keeps its fixed height at the top
        # of the pane, and when the window is small this container simply
        # shrinks and scrolls. (Transparent backgrounds are scoped with ID
        # selectors - a bare 'background: transparent' cascades onto child
        # widgets; see the #SideContent note.)
        self._info_scroll = QScrollArea(objectName="InfoScroll")
        # Tab goes to what can be used in it - a film's Continue, an actor,
        # a programme - and the column scrolls to it; never an invisible
        # stop on the column itself (ui/a11y.py).
        a11y.unfocused(self._info_scroll)
        self._info_scroll.setWidgetResizable(True)
        self._info_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._info_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._info_scroll.setStyleSheet(
            "QScrollArea#InfoScroll { background: transparent; border: 0; }")
        self._info_scroll.viewport().setObjectName("InfoViewport")
        self._info_scroll.viewport().setStyleSheet(
            "QWidget#InfoViewport { background: transparent; }")
        _info_content = QWidget(objectName="InfoContent")
        _info_content.setStyleSheet(
            "QWidget#InfoContent { background: transparent; }")
        self._info_scroll.setWidget(_info_content)
        il = QVBoxLayout(_info_content)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(12)
        # A small floor keeps at least a strip of info visible; beyond that the
        # column scrolls rather than anything overlapping.
        self._info_scroll.setMinimumHeight(96)
        dl.addWidget(self._info_scroll, 1)
        if self.player is not None:
            self._player_resize = PlayerResizeHandle(
                self.player, self._info_scroll, self.settings, det)
            dl.insertWidget(dl.indexOf(self.player) + 1, self._player_resize)

        self.stream_error = QLabel("")
        self.stream_error.setTextFormat(Qt.TextFormat.PlainText)    # the server's, the player's words
        self.stream_error.setStyleSheet(
            f"color:{P['error']}; font-size:12px;")
        self.stream_error.setWordWrap(True)
        self.stream_error.hide()
        il.addWidget(self.stream_error)
        return il

    def _build_detail_header(self, il: QVBoxLayout) -> None:
        self._detail_name = tr("detail_select_something")

        header_row = QHBoxLayout()
        header_row.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        self._detail_left_col = left_col
        self.d_logo = QLabel()
        self.d_logo.setFixedSize(84, 84)
        self.d_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.d_logo.setStyleSheet(
            f"background:{P['sel']}; border-radius:18px; "
            "font-size:30px; font-weight:700;")
        # Pin every item in this column to the left edge. Without an
        # explicit alignment a fixed-size widget (the poster) is centered
        # in the column's full width. The poster moves into the film's or
        # the channel's form as they show (mw_detail_media._detail_set_mode).
        left_col.addWidget(self.d_logo, 0, Qt.AlignmentFlag.AlignLeft)

        # Icon-only play button, laid over the poster/logo itself (a child of
        # d_logo, centred on it) rather than sitting below it - the familiar
        # "play overlay on the artwork" pattern. The triangle is drawn as an
        # icon (perfectly centred, unlike the off-centre ▶ text glyph) and
        # follows the theme accent; _position_play_over_poster keeps it centred
        # when the poster size changes. A film's form has its own Play
        # instead (hidden there).
        self.play_mpv = QPushButton(self.d_logo, objectName="PlayGhost")
        self.play_mpv.setToolTip(tr("btn_play"))
        self.play_mpv.setAccessibleName(tr("btn_play"))
        self.play_mpv.setFixedSize(30, 30)
        self.play_mpv.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_play_icon(30)
        self.play_mpv.clicked.connect(self._play_overlay_clicked)
        # Start hidden: the poster and its play overlay only appear once a
        # channel/movie/series is selected (see _show_detail), so an empty
        # detail pane has no stray box or button.
        self.d_logo.hide()
        self.play_mpv.hide()
        left_col.addStretch(1)
        header_row.addLayout(left_col)

        # A station's, a track's or a recording's words beside the poster
        # (the plain form; a film and a channel have forms of their own).
        # A plain box, NOT a scroll area: one scroll region for the whole
        # column - this box grows and the column scrolls.
        self.media_info = QFrame(objectName="MediaInfo")
        self._style_media_info()
        mi = QVBoxLayout(self.media_info)
        mi.setContentsMargins(16, 14, 16, 14)
        mi.setSpacing(8)
        self.media_plot = QLabel("", objectName="NowDesc")
        self.media_plot.setWordWrap(True)
        self.media_plot.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.media_meta = QLabel("", objectName="DetailMeta")
        self.media_meta.setWordWrap(True)
        self.media_meta.setTextFormat(Qt.TextFormat.PlainText)
        mi.addWidget(self.media_plot)
        mi.addWidget(self.media_meta)
        self.media_info.hide()
        header_row.addWidget(self.media_info, 1, Qt.AlignmentFlag.AlignTop)
        header_row.setAlignment(Qt.AlignmentFlag.AlignTop)
        il.addLayout(header_row)

        # A film's, a series' or an episode's form (mw_detail_media), and a
        # live channel's card (mw_detail_channel).
        md = self.media_detail = MediaDetail()
        md.primary_clicked.connect(self._md_primary)
        md.download_clicked.connect(self._dl_detail_clicked)
        md.favorite_toggled.connect(self._md_favorite)
        md.later_toggled.connect(self._md_later)
        md.cast_clicked.connect(self._md_cast)
        md.more_clicked.connect(self._md_more)
        md.imdb_clicked.connect(self._md_imdb)
        md.person_clicked.connect(self._md_person)
        md.hide()
        il.addWidget(md)
        self.channel_card = ChannelCard()
        self.channel_card.hide()
        il.addWidget(self.channel_card)

    def _build_detail_lists(self, il: QVBoxLayout) -> None:
        # A live channel's programmes after what is on now, under their
        # days (mw_detail_channel); the column scrolls, the list does not.
        self.prog_list = ProgrammeList()
        self.prog_list.hide()
        il.addWidget(self.prog_list)
        self._dc_wire()
        il.addStretch(1)
