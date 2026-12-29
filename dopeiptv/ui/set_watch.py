"""Settings' WATCH pages: Playback, Picture and sound, Guide, Multiview,
Recording, Casting and TV mode and remotes (their rows and keys:
docs/SETTINGS_MAP.md).

Each ``build_<page>(ctx)`` fills its page the first time it is needed
(SettingsShell.ensure_built), never as the window opens, and leaves what
the page stores and applies as ``ctx.page_commits[<page key>]``:
commit(put, changed, final), run by open_settings' commit. *ctx* is the
Settings window's SettingsContext (ui/mw_settings.py).
"""

from __future__ import annotations

import sys
from functools import partial
from typing import TYPE_CHECKING

from PyQt6 import sip
from PyQt6.QtCore import QLocale, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import (
    QComboBox, QLabel, QListWidget, QListWidgetItem, QPushButton,
)

from ..core import channel_volume, deinterlace, mv_layout, night_mode, rec_mp4, video_mode
from ..core.local_buffer import own_buffer
from ..core.recording import format_size
from ..core.workers import dir_size_bytes, run_async
from ..core.xdg import open_folder
from ..i18n import tr
from ..media.audio_effects import AudioEffectsMixin
from ..media.dvr_player import DVR_SPACE_GB, dvr_base
from ..media.embedded import SUB_COLORS, SUB_SCALES
from ..media.players import embedded_playback_reason, lacks
from . import file_pick
from . import mw_now_playing as np_keys
from ..core import beside
from .settings_ui import (
    DurationSpin, GridSpin, SizeSpin, Stepper, ValueSlider, after_shown,
    fit_to_rows, hbox, page_icon, size_text,
)
from .theme import P

if TYPE_CHECKING:
    from .mw_settings import SettingsContext


def mb_value(mb: int) -> tuple[str, str]:
    """A size in MB as Recording stores it: a number and its unit."""
    for unit, div in (("TB", 1_000_000), ("GB", 1000)):
        if mb >= div:
            return f"{mb / div:g}", unit
    return (f"{mb:g}", "MB") if mb > 0 else ("", "GB")


def build_playback(ctx: SettingsContext) -> None:
    """Playback: how a stream plays and what plays next, the stream and
    its buffer, yt-dlp's sites, and rewinding live TV."""
    win, d, play = ctx.win, ctx.dialog, ctx.pages["playback"]
    on, is_on, flag, nerd_link = ctx.on, ctx.is_on, ctx.flag, ctx.nerd_link
    play.sections([tr("mv_sec_controls"), tr("set_sec_streaming"), tr("set_card_rewind")])
    # How early the "Next episode" card appears. A number the user
    # picks rather than one guessed here: where the credits start
    # varies from show to show.
    # Seconds too: a show's credits can be twenty seconds long.
    nextup_box = win._combo(
        [("0", tr("option_off"))]
        + [(str(s), tr("opt_seconds", n=s)) for s in (10, 20, 30, 45)]
        + [(str(m * 60), tr("opt_minutes", n=m))
           for m in (1, 2, 3, 5, 10)],
        str(win.settings.value("nextup_lead_secs", "180")))
    # How far an arrow press or a notch of the wheel over the picture
    # moves (#64; EmbeddedPlayer.seek_step); the ◀ 10s / 30s ▶ buttons
    # keep their own.
    seek_box = win._combo(
        [(str(s), tr("opt_seconds", n=s)) for s in (5, 10, 15, 30)],
        str(win.settings.value("seek_step", "10")))
    fmt_box = win._combo(
        [("ts", "ts"), ("m3u8", "m3u8")],
        win.settings.value("stream_format", "ts"))
    rewind_box = win._combo(
        [("0", tr("option_off"))]
        + [(str(m), tr("opt_minutes", n=m)) for m in (1, 2, 5, 10, 15, 30)]
        + [("60", tr("dur_1h")), ("120", tr("dur_2h")),
           ("240", tr("dur_4h")), ("360", tr("dur_6h"))],
        str(win.settings.value("live_rewind_minutes", "2")))
    c = play.card(tr("set_card_controls"), section=1)
    stream_info_box = c.toggle(
        tr("setting_stream_info"), is_on("show_stream_info", "false"),
        tr("setting_stream_info_hint"))
    c.row(tr("setting_seek_step"), seek_box, tr("setting_seek_step_hint"),
          search="seek step skip jump arrow keys mouse wheel scroll seconds")
    # Stored inverted (hide_upcoming_prompt): the setting the user
    # sees is "ask"; the "Don't show again" box in the prompt hides it.
    upcoming_box = c.toggle(
        tr("set_upcoming_prompt"),
        win.settings.value("hide_upcoming_prompt", "false") != on)

    c = play.card(tr("set_card_autoplay"), section=1)
    autoplay_box = c.toggle(tr("setting_autoplay_preview"),
                            win._autoplay_preview())
    autoplay_next_box = c.toggle(
        tr("setting_autoplay_next"),
        is_on("autoplay_next_episode", "true"))
    c.row(tr("setting_nextup_lead"), nextup_box)
    # "Skip intro" over a marked intro, recap or credits (media/skip_intro.py).
    skip_box = c.toggle(tr("setting_skip_intro"), is_on("skip_intro_show", "true"),
                        tr("setting_skip_intro_hint"))
    c = play.card(tr("set_card_reconnect"), section=2)
    autorecon_box = c.toggle(tr("setting_auto_reconnect"),
                             is_on("auto_reconnect_live", "true"))
    from . import source_retry
    switch_shown = [source_retry.shown_on(win)]
    switch_box = c.toggle(tr("source_switch"), switch_shown[0],
                          tr("source_switch_hint"), badge=ctx.own())
    c.dependent_rows(c.rows[-2][0], [c.rows[-1][0]], autorecon_box.isChecked,
                    autorecon_box.toggled)
    c = play.card(tr("set_card_stream_buffer"), section=2)
    c.row(tr("setting_stream_format"), fmt_box)
    # Settings apply as they change; this one only reaches the player
    # with the next stream, so it says so.
    c.note(tr("set_next_stream_note"))
    nerd_link(c, "set_link_stream",
              [tr("nerd_probe"), tr("nerd_cache"), tr("nerd_card_hls"),
               tr("nerd_card_latency")], "player")
    # YouTube, Twitch and the like: which yt-dlp opens them
    # (mw_webstreams).
    win._build_ytdlp_card(play, d)
    # Rewinding live TV has a card of its own: how far back, the space,
    # where it is. The app's own buffer (core/dvr_session.py) for everyone: on disk
    # within the space below, downloading on through a pause. The
    # player's own memory instead only under Nerd > Player
    # (core/local_buffer.own_buffer).
    c = play.card(tr("set_card_rewind"), section=3)
    rewind_row = c.row(tr("setting_live_rewind"), rewind_box,
                       tr("setting_live_rewind_hint"))

    def kept() -> bool:
        return rewind_box.currentData() != "0" and own_buffer(win.settings)
    space_box = win._combo(
        [(v, tr("opt_gigabytes", n=v)) for v in DVR_SPACE_GB],
        str(win.settings.value("live_rewind_space_gb", "2")))
    space_row = c.row(tr("setting_dvr_space"), space_box,
                      tr("setting_dvr_space_hint"))
    # Where it is, what it takes now, and that it is only for now.
    dvr_dir = dvr_base()
    where_btn = QPushButton(tr("btn_open_folder"))
    where_btn.setToolTip(str(dvr_dir))

    def open_dvr_dir() -> None:
        dvr_dir.mkdir(parents=True, exist_ok=True)
        open_folder(dvr_dir)
    where_btn.clicked.connect(open_dvr_dir)

    def where_text(size: str) -> str:
        return tr("setting_dvr_where") + " · " + tr("dvr_where_now", size=size)
    where_row = c.row(where_text("…"), where_btn,
                      tr("setting_dvr_where_hint") + "\n" + str(dvr_dir))
    c.dependent_rows(rewind_row, (space_row, where_row), kept, rewind_box.currentIndexChanged)
    space_shown = space_box.currentData()

    def show_dvr_size(total: int) -> None:
        if not sip.isdeleted(where_row.label):
            where_row.label.setText(where_text(format_size(total)))

    def count_dvr() -> None:
        run_async(win.pool, dir_size_bytes, show_dvr_size, None, dvr_dir)
    # Counted off the window's thread once it is up: a buffer kept on
    # disk is thousands of segments, one stat each.
    after_shown(d, count_dvr)
    if not win.player:
        c = play.card(section=1)
        c.note(tr("set_no_picture",
                  reason=embedded_playback_reason(localized=True)
                  or tr("set_reason_unknown")))

    def text(key: str, default: str) -> str:
        return str(win.settings.value(key, default))
    for box, key, default in (
            (fmt_box, "stream_format", "ts"), (nextup_box, "nextup_lead_secs", "180"),
            (seek_box, "seek_step", "10"),
            (rewind_box, "live_rewind_minutes", "2"), (space_box, "live_rewind_space_gb", "2")):
        ctx.shown.add(box, partial(text, key, default), key)
    for box, key, default in (
            (stream_info_box, "show_stream_info", "false"), (autoplay_box, "autoplay_preview", "false"),
            (autoplay_next_box, "autoplay_next_episode", "true"), (skip_box, "skip_intro_show", "true"),
            (autorecon_box, "auto_reconnect_live", "true")):
        ctx.shown.add(box, partial(is_on, key, default), key)
    ctx.shown.add(upcoming_box, lambda: not is_on("hide_upcoming_prompt", "false"), "hide_upcoming_prompt")
    ctx.shown.add(switch_box, lambda: source_retry.shown_on(win), source_retry.KEY)

    def commit_playback(put, changed: set, final: bool) -> None:
        nonlocal space_shown
        put("stream_format", fmt_box.currentData())
        # Stored inverted: the switch asks whether to *show* the
        # prompt.
        put("hide_upcoming_prompt",
            "false" if upcoming_box.isChecked() else "true")
        put("show_stream_info", flag(stream_info_box))
        put("autoplay_preview", flag(autoplay_box))
        put("autoplay_next_episode", flag(autoplay_next_box))
        put("nextup_lead_secs", nextup_box.currentData())
        if skip_box.isChecked() != is_on("skip_intro_show", "true"):
            put("skip_intro_show", flag(skip_box))      # on and never set: no setting
        put("seek_step", seek_box.currentData())
        put("auto_reconnect_live", flag(autorecon_box))
        want = switch_box.isChecked()
        if want != switch_shown[0] and put(source_retry.KEY, flag(switch_box)) is not False:
            switch_shown[0] = want
            if not want:
                put("nerd_failover", "false")   # Nerd's own switch from before: off with it
        put("live_rewind_minutes", rewind_box.currentData())
        space = space_box.currentData()
        if space != space_shown and put("live_rewind_space_gb", space) is not False:
            space_shown = space
    ctx.page_commits["playback"] = commit_playback


def build_audio(ctx: SettingsContext) -> None:
    """Picture and sound on one page (they were two pages of four and five
    rows, both about how a stream plays): the audio and subtitle languages,
    night mode for the sound, the volume per channel, the subtitles' look, the picture and its
    decoding."""
    win, audio = ctx.win, ctx.pages["audio"]
    is_on, flag, own, nerd_link = ctx.is_on, ctx.flag, ctx.own, ctx.nerd_link
    audio.sections([tr("setting_subtitles"), tr("set_sec_sound"), tr("set_sec_picture")])
    LANGS = [
        ("", tr("option_lang_auto")), ("swe", tr("lang_swe")),
        ("eng", tr("lang_eng")), ("nor", tr("lang_nor")),
        ("dan", tr("lang_dan")), ("fin", tr("lang_fin")),
        ("ger", tr("lang_ger")), ("fre", tr("lang_fre")),
        ("spa", tr("lang_spa")), ("ita", tr("lang_ita")),
        ("por", tr("lang_por")), ("pol", tr("lang_pol")),
        ("ara", tr("lang_ara")), ("tur", tr("lang_tur")),
    ]
    alang_box = win._combo(LANGS, win.settings.value("audio_lang", ""))
    sub_box = win._combo(
        [("off", tr("option_sub_off")), ("auto", tr("option_sub_auto")),
         ("lang", tr("option_sub_lang")),
         *([] if lacks("sub-forced-only") and win.settings.value("sub_mode", "auto") != "forced"
           else [("forced", tr("option_sub_forced"))])],
        win.settings.value("sub_mode", "auto"))
    slang_box = win._combo(LANGS, win.settings.value("sub_lang", ""))
    slang2_box = win._combo(LANGS, win.settings.value("sub_lang2", ""))
    c = audio.card(tr("set_card_sub_language"), section=1)
    off_hint = tr("settings_subtitles_off_hint")
    sub_row = c.row(tr("setting_subtitles"), sub_box, off_hint, badge=own())
    lang_row = c.row(tr("setting_sub_lang"), slang_box, tr("setting_sub_lang_ttx_hint"), badge=own())
    fallback_row = c.row(tr("setting_sub_lang_fallback"), slang2_box, badge=own())
    sub_live_box = c.toggle(tr("setting_sub_live"), is_on("sub_live", "true"),
                            tr("setting_sub_live_hint"), badge=own())
    live_row = c.rows[-1][0]

    def subs_on() -> bool:
        return sub_box.currentData() != "off"

    def sub_hint() -> None:
        hint = "" if subs_on() else off_hint
        sub_row.hint_label.setText(hint)
        sub_row.hint_label.setVisible(bool(hint))
        sub_box.setAccessibleDescription(hint)

    sub_box.currentIndexChanged.connect(sub_hint)
    sub_hint()
    c.dependent_rows(sub_row, (lang_row, fallback_row, live_row), subs_on,
                    sub_box.currentIndexChanged)

    def sub_values() -> dict:
        return {"sub_lang": slang_box.currentData(), "sub_lang2": slang2_box.currentData(),
                "sub_live": flag(sub_live_box)}

    subs_shown = sub_values()
    sub_size_box = win._combo(
        [(v, tr("opt_percent", n=v)) for v in SUB_SCALES],
        str(win.settings.value("sub_scale", "100")))
    sub_color_box = win._combo(
        [(key, tr(f"option_sub_color_{key}")) for key in SUB_COLORS],
        win.settings.value("sub_color", "white"))
    c = audio.card(tr("set_card_sub_look"), section=1)
    c.row(tr("setting_sub_size"), sub_size_box)
    c.row(tr("setting_sub_color"), sub_color_box)
    sub_box_box = c.toggle(tr("setting_sub_box"),
                           is_on("sub_background", "false"),
                           tr("setting_sub_box_hint"))
    # Subtitles made on this computer from a file's own sound: the model to
    # use and the models downloaded (ui/mw_whisper.py).
    whisper_box = win._whisper_card(audio, ctx.dialog)

    c = audio.card(tr("cast_audio"), section=2)
    c.row(tr("setting_audio_lang"), alang_box, tr("set_next_stream_note"),
          badge=own())
    # Night mode for the sound, beside its language (it was on Playback):
    # the player's menu and its key turn it on too, live.
    # What the player cannot do stands there off and locked, and what was
    # chosen is kept for the day it can (media/players.lacks).
    from ..core import nerd
    past = " " + tr("sound_untouched_note") if nerd.sends_untouched(win.settings) and not lacks("audio-spdif") else ""
    night_box = c.toggle(tr("night_mode"), night_mode.enabled(win.settings) and not lacks("af"),
                         tr("player_lacks") if lacks("af") else tr("night_mode_hint") + past)
    night_box.setEnabled(not lacks("af"))
    # Each channel's own volume, learnt by itself (core/channel_volume.py).
    chvol_box = c.toggle(tr("setting_channel_volume"), channel_volume.enabled(win.settings),
                         tr("setting_channel_volume_hint"))

    # -- Picture (on the same page) ------------------------------------
    aspect_box = win._combo(
        [("auto", tr("option_aspect_auto")), ("16:9", "16:9"),
         ("4:3", "4:3"), ("2.35:1", "2.35:1"),
         ("stretch", tr("option_aspect_stretch"))],
        win.settings.value("aspect_mode", "auto"))
    def stored_sharpen() -> float:
        try:
            return min(3.0, max(0.0, float(
                win.settings.value("video_sharpen", 0.0) or 0.0)))
        except (TypeError, ValueError):
            return 0.0
    # A slider, not four presets: with settings applied as they
    # change, the picture sharpens under it while it is dragged.
    sharpen_box = ValueSlider(
        0.0, 3.0, 0.0 if lacks("sharpen") else stored_sharpen(), scale=10,
        text=lambda v: tr("option_off") if v == 0
        else QLocale().toString(v, "f", 1))
    sharpen_box.setAccessibleName(tr("setting_sharpen"))
    sharpen_box.setEnabled(not lacks("sharpen"))
    tonemap_box = win._combo(
        [("auto", tr("option_tonemap_auto")), ("hable", "Hable"),
         ("mobius", "Mobius"), ("reinhard", "Reinhard"),
         ("bt.2390", "BT.2390"), ("clip", tr("option_tonemap_clip"))],
        "auto" if lacks("tone-mapping") else win.settings.value("video_tonemapping", "auto"))
    tonemap_box.setEnabled(not lacks("tone-mapping"))
    hwdec_box = win._combo(
        [("no", tr("option_hwdec_off")),
         ("auto-copy-safe", tr("option_hwdec_safe")),
         ("auto-safe", tr("option_hwdec_direct"))],
        str(win.settings.value("hwdec_mode", "") or "no"))
    # One's own music and the radio (ui/mw_now_playing.py): an even loudness
    # from the songs' own tags, and the cover and words where the picture is.
    c = audio.card(tr("nav_music"), section=2)
    level_box = c.toggle(tr("set_music_level"), is_on(np_keys.LEVEL_KEY, "true") and not lacks("replaygain"),
                         tr("player_lacks") if lacks("replaygain") else tr("set_music_level_hint") + past)
    level_box.setEnabled(not lacks("replaygain"))
    # A song and a video at once: the song beside the video, the video
    # muted until its sound is turned on (ui/mw_side_music.py).
    beside_box = win._combo([(beside.ASK, tr("beside_opt_ask")), (beside.BOTH, tr("beside_both")),
                             (beside.ONE, tr("beside_opt_one"))], beside.choice(win.settings))
    c.row(tr("setting_beside"), beside_box, tr("setting_beside_hint"))

    def music_style():
        if is_on(np_keys.COVER_KEY, "true") or not is_on("vis_on", "true") or lacks("lavfi-complex"):
            return "cover"
        return win.settings.value("vis_style", "bars")

    style_box = win._combo([("cover", tr("np_cover_words")),
                            *((s, tr(f"vis_style_{s}")) for s in AudioEffectsMixin.VIS_STYLES
                              if not lacks("lavfi-complex"))],
                           music_style())
    c.row(tr("vis_title"), style_box)
    # Decoding before Video: what decides whether 4K plays smoothly at all
    # comes before the picture's finer points.
    c = audio.card(tr("set_card_decoding"), section=3)
    # What decodes now, under the choice (mw_hwdec_hint): read once a
    # second while the page shows, so a choice is seen to take.
    from .mw_hwdec_hint import decoder_words
    hwdec_now = QLabel()
    hwdec_now.setObjectName("SettingsHint")
    # The size of every other hint (settings_ui._muted): it stood out in
    # the window's own type.
    hwdec_now.setStyleSheet("font-size:12px;")
    hwdec_now.setTextFormat(Qt.TextFormat.PlainText)
    hwdec_now.setWordWrap(True)

    def show_hwdec_now() -> None:
        if not sip.isdeleted(hwdec_now):
            hwdec_now.setText(decoder_words(*win._decoder_now()))
    show_hwdec_now()
    hwdec_tick = QTimer(hwdec_now)
    hwdec_tick.setInterval(1000)
    hwdec_tick.timeout.connect(lambda: show_hwdec_now() if hwdec_now.isVisible() else None)
    hwdec_tick.start()
    c.row(tr("setting_hwdec"), hwdec_box, tr("setting_hwdec_hint"), below=hwdec_now)
    note = tr("set_next_stream_note")
    if sys.platform.startswith("linux"):
        # Direct's zero-copy needs the GPU's render node handed to a new
        # render context, and EGL on X11, both at a start (core/hwdec.py).
        note += " " + tr("setting_hwdec_linux_note").format(direct=tr("option_hwdec_direct"))
    c.note(note)                    # one line under the row, not two rows of their own
    c = audio.card(tr("sec_video"), section=3)
    # A Mac alone has the two; it goes over to OpenGL by itself where Metal
    # cannot (media/video_thread.py), and this is the way back by hand.
    mac_box = win._combo([(video_mode.METAL, "Metal"), (video_mode.OPENGL, "OpenGL")],
                         video_mode.mac_way(win.settings.value(video_mode.MAC_KEY, "")))
    if sys.platform == "darwin":
        c.row(tr("setting_mac_picture"), mac_box, tr("setting_mac_picture_hint"),
              search="Metal OpenGL graphics black picture stutter")
        ctx.shown.add(mac_box, lambda: video_mode.mac_way(win.settings.value(video_mode.MAC_KEY, "")),
                      video_mode.MAC_KEY)
    c.row(tr("setting_aspect_ratio"), aspect_box)
    # Off (the default), Automatic (interlaced pictures alone), Always -
    # core/deinterlace.py; "true" / "false" of the old switch read as chosen.
    deint_box = win._combo(
        [(deinterlace.AUTO, tr("option_deint_auto")), (deinterlace.ALWAYS, tr("option_deint_always")),
         (deinterlace.OFF, tr("option_off"))],
        deinterlace.mode(win.settings.value(deinterlace.KEY)))
    c.row(tr("setting_deinterlace"), deint_box, tr("setting_deinterlace_hint"),
          search="deinterlace interlaced 1080i 576i combing grainy lines")
    c.row(tr("setting_sharpen"), sharpen_box)
    c.row(tr("setting_tonemapping"), tonemap_box)
    nerd_link(c, "set_link_picture",
              [tr("nerd_spdif"), tr("nerd_sync"), tr("nerd_interpolation"),
               tr("nerd_adelay")], "player")

    for box, key, default in (
            (alang_box, "audio_lang", ""), (sub_box, "sub_mode", "auto"), (slang_box, "sub_lang", ""),
            (slang2_box, "sub_lang2", ""), (sub_size_box, "sub_scale", "100"),
            (sub_color_box, "sub_color", "white"), (aspect_box, "aspect_mode", "auto"),
            (tonemap_box, "video_tonemapping", "auto")):
        ctx.shown.add(box, partial(win.settings.value, key, default), key)
    ctx.shown.add(hwdec_box, lambda: str(win.settings.value("hwdec_mode", "") or "no"), "hwdec_mode")
    for box, key, default in ((sub_live_box, "sub_live", "true"),
                              (sub_box_box, "sub_background", "false"),
                              (level_box, np_keys.LEVEL_KEY, "true")):
        ctx.shown.add(box, partial(is_on, key, default), key)
    ctx.shown.add(night_box, lambda: night_mode.enabled(win.settings), night_mode.KEY)
    ctx.shown.add(chvol_box, lambda: channel_volume.enabled(win.settings), channel_volume.SWITCH)
    ctx.shown.add(beside_box, lambda: beside.choice(win.settings), beside.KEY, beside.OLD_KEY)
    ctx.shown.add(style_box, music_style, np_keys.COVER_KEY, "vis_on", "vis_style")
    if whisper_box.count():
        from ..core import whisper
        ctx.shown.add(whisper_box, win._whisper_model_key, whisper.MODEL_KEY)
    ctx.shown.add(deint_box, lambda: deinterlace.mode(win.settings.value(deinterlace.KEY)), deinterlace.KEY)
    ctx.shown.add(sharpen_box, stored_sharpen, "video_sharpen")

    def commit_audio(put, changed: set, final: bool) -> None:
        put("audio_lang", alang_box.currentData())
        # Only when switched: off and never set is no setting.
        if night_box.isEnabled() and night_box.isChecked() != night_mode.enabled(win.settings):
            put(night_mode.KEY, flag(night_box))
        if night_mode.KEY in changed and win.player:
            win.player.set_night_mode(night_box.isChecked())
        if chvol_box.isChecked() != channel_volume.enabled(win.settings):
            put(channel_volume.SWITCH, flag(chvol_box))     # on and never set: no setting
        # On and never set: no setting, as the switches above.
        if level_box.isEnabled() and level_box.isChecked() != is_on(np_keys.LEVEL_KEY, "true"):
            put(np_keys.LEVEL_KEY, flag(level_box))
        if beside_box.currentData() != beside.choice(win.settings):
            put(beside.KEY, beside_box.currentData())
            put(beside.OLD_KEY, beside.old_value(beside_box.currentData()))
        style = style_box.currentData()
        if style and style != music_style():
            put(np_keys.COVER_KEY, "true" if style == "cover" else "false")
            if style != "cover":
                put("vis_on", "true")
                put("vis_style", style)
            if win.player:
                if style == "cover":
                    win._np_cover_choose()
                else:
                    win._vis_choose(True, style)
        if np_keys.LEVEL_KEY in changed and win.player:
            lp = getattr(win, "_last_playback", None) or {}
            win._np_level(lp.get("url"), False)
        put("sub_mode", sub_box.currentData())
        # A hidden row must not replace a stored preference with the
        # dropdown's default. Keep edits made just before switching off.
        for key, value in sub_values().items():
            if value != subs_shown[key] and put(key, value) is not False:
                subs_shown[key] = value
        put("sub_scale", sub_size_box.currentData())
        put("sub_color", sub_color_box.currentData())
        put("sub_background", flag(sub_box_box))
        # This computer's: written only once another model is picked.
        if whisper_box.count() and whisper_box.currentData() != win._whisper_model_key():
            put(whisper.MODEL_KEY, whisper_box.currentData())
        put("aspect_mode", aspect_box.currentData())
        put("hwdec_mode", hwdec_box.currentData())
        if "hwdec_mode" in changed and win.player:
            # Stage it for the next mpv build (a fresh core reads the
            # widget attribute, not live settings). A changed decode
            # mode takes effect on the next opened stream - we never
            # re-assign hwdec on the running stream, which would
            # reinitialise the decoder and glitch the video.
            win.player.video.hwdec_pref = hwdec_box.currentData()
        # Metal and never set: no setting. Every picture goes over to it now.
        if mac_box.currentData() != video_mode.mac_way(win.settings.value(video_mode.MAC_KEY, "")):
            put(video_mode.MAC_KEY, mac_box.currentData())
            if video_mode.choose_mac_way(mac_box.currentData()):
                from ..media.video_thread import mac_way_chosen
                mac_way_chosen()
        # Written only once changed: never written reads as the default, Off.
        if deint_box.currentData() != deinterlace.mode(win.settings.value(deinterlace.KEY)):
            put(deinterlace.KEY, deinterlace.stored(deint_box.currentData()))
        if sharpen_box.isEnabled():
            put("video_sharpen", f"{sharpen_box.value():.1f}")
        if tonemap_box.isEnabled():
            put("video_tonemapping", tonemap_box.currentData())
    ctx.page_commits["audio"] = commit_audio


def build_guide(ctx: SettingsContext) -> None:
    """The programme guide: how many programmes ahead, the line at the
    current time, its offsets, its data fetched again or cleared."""
    win, guide = ctx.win, ctx.pages["guide"]
    flag = ctx.flag
    epg_count_box = Stepper(lo=win.EPG_UPCOMING_MIN,
                            hi=win.EPG_UPCOMING_MAX,
                            value=win._epg_upcoming_count())

    def stored_delay(key: str) -> int:
        try:
            return int(win.settings.value(key, 0))
        except (TypeError, ValueError):
            return 0

    def delay_box(key: str) -> Stepper:
        spin = DurationSpin(tr("delay_later"), tr("delay_earlier"),
                            tr("delay_none"), tr("opt_hours"),
                            tr("opt_minutes"))
        spin.setValue(stored_delay(key))
        # As wide as its longest text, so stepping never resizes it.
        fm = spin.fontMetrics()
        widest = max(fm.horizontalAdvance(spin.textFromValue(v))
                     for v in (-1425, 1425, -1439, 1439, 0))
        return Stepper(spin, width=widest + 80)

    replay_delay_box = delay_box("replay_delay_min")
    epg_delay_box = delay_box("epg_delay_min")
    c = guide.card()
    c.row(tr("setting_upcoming_count"), epg_count_box)
    now_line_box = c.toggle(
        tr("set_guide_now_line"),
        win.settings.value("guide_now_line", "false") == "true",
        tr("set_guide_now_line_hint"))
    from . import genre_colours
    genre_box = c.toggle(tr("set_guide_genre"), genre_colours.on(win.settings),
                         tr("set_guide_genre_hint"))
    only_box = c.toggle(tr("guide_only_with_epg"), ctx.is_on("guide_only_with_epg", "false"),
                        tr("guide_only_with_epg_hint"))
    c = guide.card(tr("set_card_offsets"))
    c.row(tr("setting_replay_delay"), replay_delay_box,
          tr("set_replay_delay_hint"))
    c.row(tr("setting_epg_delay"), epg_delay_box,
          tr("set_epg_delay_hint"))
    refresh_epg_btn = QPushButton(tr("btn_refresh_epg"))
    clear_epg_btn = QPushButton(tr("btn_clear_epg"))
    refresh_epg_btn.clicked.connect(win._refresh_epg_now)
    clear_epg_btn.clicked.connect(win._clear_epg_cache)
    c = guide.card(tr("set_card_guide_data"))
    c.layout_row(hbox(refresh_epg_btn, clear_epg_btn),
                 tr("setting_epg_cache"))
    # A guide service of the person's own (providers/schedules_direct.py).
    from .sd_settings import build_card
    build_card(guide, win)

    c = guide.card()
    c.link(tr("set_card_rewind"), "", tr("tab_playback"),
           lambda: ctx.shell.follow_link("playback", section=3))
    c.link(tr("tab_recording"), f"{tr('set_card_padding')} · {tr('set_card_series')}",
           tr("set_sec_scheduling"), lambda: ctx.shell.follow_link("recording", section=2))

    ctx.shown.add(epg_count_box, win._epg_upcoming_count, "epg_upcoming_count")
    for box, key in ((replay_delay_box, "replay_delay_min"), (epg_delay_box, "epg_delay_min")):
        ctx.shown.add(box, partial(stored_delay, key), key)
    for toggle, key in ((now_line_box, "guide_now_line"), (only_box, "guide_only_with_epg")):
        ctx.shown.add(toggle, partial(ctx.is_on, key, "false"), key)
    ctx.shown.add(genre_box, lambda: genre_colours.on(win.settings), genre_colours.KEY)

    def commit_guide(put, changed: set, final: bool) -> None:
        # Stored once it is chosen: OK with nothing touched writes
        # nothing.
        if (flag(now_line_box) == "true"
                or win.settings.value("guide_now_line") is not None):
            put("guide_now_line", flag(now_line_box))
        if "guide_now_line" in changed:
            import time as _time

            from .epg_grid import EpgGrid
            for grid in win.findChildren(EpgGrid):
                grid._place_now_line(_time.time())
        # Stored once it is turned off (on by default), or changed back.
        if (not genre_box.isChecked()
                or win.settings.value(genre_colours.KEY) is not None):
            put(genre_colours.KEY, flag(genre_box))
        if genre_colours.KEY in changed:
            from .epg_grid import EpgGrid
            for grid in win.findChildren(EpgGrid):
                grid.set_genre_colours(genre_box.isChecked())
        if only_box.isChecked() or win.settings.value("guide_only_with_epg") is not None:
            put("guide_only_with_epg", flag(only_box))
        if "guide_only_with_epg" in changed:
            from .epg_grid import EpgGrid
            for grid in win.findChildren(EpgGrid):
                grid.set_only_with_epg(only_box.isChecked())
        put("epg_upcoming_count", epg_count_box.value())
        put("replay_delay_min", replay_delay_box.value())
        put("epg_delay_min", epg_delay_box.value())
        if "epg_delay_min" in changed:
            win.xmltv.delay_minutes = win._epg_delay_minutes()
            from .epg_grid import EpgGrid
            for grid in win.findChildren(EpgGrid):
                if grid.filter.stale():
                    grid._build()
            win._search_rules_check()
    ctx.page_commits["guide"] = commit_guide


def build_multiview(ctx: SettingsContext) -> None:
    """Multiview: its window, what it does and its controls."""
    win, mv = ctx.win, ctx.pages["multiview"]
    is_on, flag = ctx.is_on, ctx.flag
    c = mv.card(tr("mv_sec_window"))
    mv_titlebar_box = c.toggle(tr("mv_set_titlebar"),
                               not is_on("mv_frameless", "true"))
    mv_ontop_box = c.toggle(tr("mv_set_on_top"),
                            is_on("mv_on_top", "false"))
    mv_geo_box = c.toggle(tr("mv_set_remember_geo"),
                          is_on("mv_remember_geo", "true"))
    # The grids, and one big cell with three or five small ones
    # (core/mv_layout.py): a grid stored as its number, as it always was.
    mv_cells_box = QComboBox()
    for n, label in ((2, "2  (1 × 2)"), (4, "4  (2 × 2)"),
                     (6, "6  (2 × 3)"), (9, "9  (3 × 3)"),
                     ("1+3", tr("mv_layout_13")), ("1+5", tr("mv_layout_15"))):
        mv_cells_box.addItem(label, n)

    def stored_layout() -> int | str:
        cur = mv_layout.parse(win.settings.value("mv_cells", 4))
        return int(cur) if cur in mv_layout.GRIDS else cur
    mv_cells_box.setCurrentIndex(max(0, mv_cells_box.findData(stored_layout())))
    c.row(tr("mv_set_cells"), mv_cells_box)
    c = mv.card(tr("mv_sec_behavior"))
    mv_stop_box = c.toggle(tr("mv_set_stop_docked"),
                           is_on("mv_stop_docked", "true"))
    mv_unmute_box = c.toggle(tr("mv_set_new_unmuted"),
                             is_on("mv_new_unmuted", "true"))
    mv_conflict_box = QComboBox()
    mv_conflict_box.addItem(tr("mv_conflict_ask"), "ask")
    mv_conflict_box.addItem(tr("mv_close"), "close")
    mv_conflict_box.addItem(tr("mv_keep"), "keep")
    cur_mode = str(win.settings.value("mv_conflict_mode", "ask"))
    mv_conflict_box.setCurrentIndex(
        max(0, mv_conflict_box.findData(cur_mode)))
    c.row(tr("mv_set_conflict"), mv_conflict_box)
    c = mv.card(tr("mv_sec_controls"))

    def whole(key: str, default: int) -> int:
        try:
            return int(float(win.settings.value(key, default)))
        except (TypeError, ValueError):
            return default

    mv_hide_spin = Stepper(lo=1, hi=15, value=whole("mv_autohide_secs", 2))
    c.row(tr("mv_set_autohide"), mv_hide_spin)
    mv_step_spin = Stepper(lo=1, hi=60, value=whole("mv_seek_step_min", 5))
    c.row(tr("mv_set_seek_step"), mv_step_spin)
    mv_info_btn = QPushButton(tr("mv_set_reset_info"))
    mv_info_btn.clicked.connect(
        lambda: win.settings.setValue("mv_info_seen", "false"))
    c.layout_row(hbox(mv_info_btn))

    ctx.shown.add(mv_titlebar_box, lambda: not is_on("mv_frameless", "true"), "mv_frameless")
    for box, key, default in ((mv_ontop_box, "mv_on_top", "false"),
                              (mv_geo_box, "mv_remember_geo", "true"),
                              (mv_stop_box, "mv_stop_docked", "true"),
                              (mv_unmute_box, "mv_new_unmuted", "true")):
        ctx.shown.add(box, partial(is_on, key, default), key)
    ctx.shown.add(mv_conflict_box, lambda: str(win.settings.value("mv_conflict_mode", "ask")),
                  "mv_conflict_mode")
    ctx.shown.add(mv_hide_spin, lambda: whole("mv_autohide_secs", 2), "mv_autohide_secs")
    ctx.shown.add(mv_step_spin, lambda: whole("mv_seek_step_min", 5), "mv_seek_step_min")
    ctx.shown.add(mv_cells_box, stored_layout, "mv_cells")

    def commit_multiview(put, changed: set, final: bool) -> None:
        put("mv_frameless",
            "false" if mv_titlebar_box.isChecked() else "true")
        put("mv_on_top", flag(mv_ontop_box))
        put("mv_remember_geo", flag(mv_geo_box))
        put("mv_stop_docked", flag(mv_stop_box))
        put("mv_new_unmuted", flag(mv_unmute_box))
        put("mv_conflict_mode", mv_conflict_box.currentData())
        put("mv_autohide_secs", mv_hide_spin.value())
        put("mv_seek_step_min", mv_step_spin.value())
        put("mv_cells", mv_cells_box.currentData())
    ctx.page_commits["multiview"] = commit_multiview


#: How the computer is woken, by the system's own names (core/wake_timer.py).
_WAKE_HOW = {"windows": "Task Scheduler", "rtcwake": "rtcwake", "systemd": "systemd"}


def _wake_card(win, d, c):
    """Recording's "Wake the computer for recordings" (core/rec_wake.py):
    the switch, and under it what this computer allows - looked at off the
    window's thread (core/wake_timer.check runs the system's tools) - and
    when it wakes next. Returns the switch."""
    from ..core import rec_wake
    from .qt_i18n import format_when
    nowhere = rec_wake.available()
    box = c.toggle(tr("rec_wake_setting"), rec_wake.enabled(win.settings), tr("rec_wake_hint"))
    # Where it cannot be: only turned off.
    box.setEnabled(not nowhere or box.isChecked())
    note = c.note(tr("rec_wake_checking"))
    note.setWordWrap(True)
    seen: list = [None]

    def words() -> str:
        if nowhere:
            return tr({rec_wake.MACOS: "rec_wake_no_macos",
                       rec_wake.SNAP: "rec_wake_no_snap"}.get(nowhere, "rec_wake_no_flatpak"))
        check = seen[0]
        if check is None:
            return tr("rec_wake_checking")
        if not check.how:
            return tr("rec_wake_no_linux")
        parts = [tr("rec_wake_ready", how=_WAKE_HOW.get(check.how, check.how))]
        if check.timers_off == "ac":
            parts.append(tr("rec_wake_timers_off"))
        elif check.timers_off == "dc":
            parts.append(tr("rec_wake_timers_battery"))
        if box.isChecked() and win.rec.wake_error():
            parts.append(tr("rec_wake_failed"))
        nxt = win.rec.wake_next() if box.isChecked() else None
        if nxt is not None:
            parts.append(tr("rec_wake_at", time=format_when(nxt.at)))
        # What is set does not outlive the app (RecordingManager._wake_at_close).
        parts.append(tr("rec_wake_closes"))
        return "\n".join(parts)

    def say() -> None:
        if not sip.isdeleted(note):
            note.setText(words())

    def checked(c_) -> None:
        seen[0] = c_
        say()

    def failed(_err=None) -> None:
        from ..core.wake_timer import Check, NOT_ALLOWED
        checked(Check(why=NOT_ALLOWED))

    if not nowhere:
        run_async(win.pool, win.rec.wake_check, checked, failed)
    box.toggled.connect(lambda _on: say())
    win.rec.wake_changed.connect(say)
    d.destroyed.connect(lambda *_: _let_go(lambda: win.rec.wake_changed, say))
    say()
    return box


def _let_go(signal_of, slot) -> None:
    # The signal looked up here, inside the try: the recorder may be gone
    # first as the window closes, and reading its signal then raised.
    try:
        signal_of().disconnect(slot)
    except (TypeError, RuntimeError, AttributeError):
        pass


def build_recording(ctx: SettingsContext) -> None:
    """Recording storage and format, scheduling (including Enigma2 AutoTimer
    rules), and the folder and limits for offline downloads."""
    win, d, rec = ctx.win, ctx.dialog, ctx.pages["recording"]
    flag, nerd_link = ctx.flag, ctx.nerd_link
    rec.sections([tr("set_sec_storage"), tr("set_sec_scheduling"), tr("set_card_downloads")])
    rec_dir_btn = QPushButton(tr("btn_choose_folder"))
    c = rec.card(tr("set_card_folder"), section=1)
    rec_dir_row = c.row(tr("rec_saved_in"), rec_dir_btn,
                        win.rec.directory())

    def pick_rec_dir():
        path = file_pick.folder(d, tr("rec_choose_folder_title"), win.rec.directory())
        if path:
            win.rec.set_directory(path)
            rec_dir_row.hint_label.setText(path)
            if win.mode == "rec":
                win._load_categories()

    rec_dir_btn.clicked.connect(pick_rec_dir)

    # A size and its unit in one stepper ("4.5 GB", "No limit"),
    # where a text box took a number and a dropdown beside it took
    # the unit.
    def stored_mb(vkey: str, ukey: str) -> int:
        try:
            val = float(win.settings.value(vkey, 0) or 0)
        except (TypeError, ValueError):
            val = 0.0
        mult = {"MB": 1, "GB": 1000, "TB": 1_000_000}.get(
            str(win.settings.value(ukey, "GB")), 1000)
        return max(0, round(val * mult))

    rec_max_mb = stored_mb("rec_max_value", "rec_max_unit")
    rec_total_mb = stored_mb("rec_total_value", "rec_total_unit")
    rec_max_spin = SizeSpin(
        [0, 500, 1000, 2000, 3000, 4000, 5000, 8000, 10000, 15000, 20000,
         25000, 30000, 40000, 50000, 75000, 100000, 150000, 200000,
         250000, 500000, 1_000_000, 2_000_000], tr("rec_cap_no_limit"),
        rec_max_mb)
    rec_total_spin = SizeSpin(
        [0, 10000, 25000, 50000, 100000, 200000, 250000, 500000,
         750000, 1_000_000, 1_500_000, 2_000_000, 3_000_000, 4_000_000,
         5_000_000, 8_000_000, 10_000_000, 20_000_000],
        tr("rec_cap_no_limit"), rec_total_mb)
    rec_max_spin.setValue(rec_max_mb)
    rec_total_spin.setValue(rec_total_mb)
    rec_max_box = Stepper(rec_max_spin, width=rec_max_spin.widest() + 80)
    rec_total_box = Stepper(rec_total_spin,
                            width=rec_total_spin.widest() + 80)
    # Saved as MP4 once a recording ended well (core/rec_mp4.py).
    mp4_box = c.toggle(tr("rec_mp4_setting"), rec_mp4.enabled(win.settings),
                       tr("rec_mp4_hint"))
    mp4_row = c.rows[-1][0]
    # Teletext and DVB subtitles cannot go in an MP4: such a
    # recording may stay a .ts (only asked while recordings become
    # MP4s).
    keep_subs_box = c.toggle(tr("rec_mp4_keep_subs"), rec_mp4.keep_subs(win.settings),
                             tr("rec_mp4_keep_subs_hint"))
    c.dependent_rows(mp4_row, (c.rows[-1][0],), mp4_box.isChecked, mp4_box.toggled)
    # The adverts found by comskip where it is installed (core/comskip.py):
    # never downloaded, the recording never changed.
    from ..core import comskip
    skipper = comskip.find()
    comskip_box = c.toggle(
        tr("rec_comskip_setting"), comskip.enabled(win.settings),
        tr("rec_comskip_hint") + "\n" + (tr("rec_comskip_found", path=skipper) if skipper
                                         else tr("rec_comskip_missing")))
    # Without comskip it would do nothing: only turned off then.
    comskip_box.setEnabled(bool(skipper) or comskip_box.isChecked())
    nerd_link(c, "set_link_rec",
              [tr("nerd_card_rec_files"), tr("nerd_card_rec_after")],
              "serve")
    c = rec.card(tr("set_card_limits"), section=1)
    c.row(tr("rec_max_label"), rec_max_box)
    c.row(tr("rec_total_label"), rec_total_box)
    rk, rexe = win.rec.recorder()
    c = rec.card(section=1)
    c.note(tr("rec_recorder_found", kind=rk, path="dopeIPTV" if rk == "dopeplayer" else rexe) if rexe
           else tr("rec_recorder_missing"))
    c.note(tr("rec_howto_hint"))

    # Minutes before and after a programme recorded from the guide
    # (and by a series rule); 0 and 0 record its listed times, as
    # before.
    from ..core import series_rules as srules
    pad_before, pad_after = srules.padding(win.settings)
    pads_shown = {srules.PAD_BEFORE_KEY: pad_before, srules.PAD_AFTER_KEY: pad_after}

    def pad_box(grid: list[int], value: int, name: str) -> Stepper:
        spin = GridSpin(sorted(set(grid) | {value}),
                        lambda v: tr("opt_minutes", n=v))
        spin.setValue(value)
        box = Stepper(spin, width=spin.widest() + 80)
        box.setAccessibleName(name)
        return box

    pad_before_box = pad_box([0, 1, 2, 3, 5, 10, 15, 20, 30], pad_before,
                             tr("rec_pad_before"))
    pad_after_box = pad_box([0, 1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 90,
                             120], pad_after, tr("rec_pad_after"))
    c = rec.card(tr("set_card_padding"), section=2)
    c.row(tr("rec_pad_before"), pad_before_box, tr("rec_pad_before_hint"))
    c.row(tr("rec_pad_after"), pad_after_box, tr("rec_pad_after_hint"))
    # Series recordings: the rules of the source in use, deleted at
    # once (with the recordings they scheduled that have not
    # started).
    series_card = rec.card(tr("set_card_series"), section=2)
    rule_list = QListWidget(objectName="SeriesRuleList")
    rec_icon = page_icon("rec", win._action_pixmap, 16)
    # A rule that reminds instead of recording wears the guide's
    # bell.
    from .epg_grid import EpgGrid
    bell_icon = QIcon(EpgGrid._bar_pixmap("bell", QColor(P["text2"])))
    # An Enigma2 box's own AutoTimer rules join the app's, each row
    # saying who records it (ui/autotimer_ui.py).
    from .autotimer_ui import BoxRules, marked
    box_rules = BoxRules(win, rule_list, lambda: refill_rules(), d,
                         lambda: series_card.refresh())
    box_icon = page_icon("tv", win._action_pixmap, 16)

    def fill_rules() -> None:
        rule_list.clear()
        for r in sorted(win.series_rules.rules(),
                        key=lambda r: srules.norm(r.get("text"))):
            label = win._series_rule_label(r)
            item = QListWidgetItem(
                bell_icon if srules.action(r) == srules.REMIND else rec_icon,
                marked(label, False) if box_rules.marks else label)
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            rule_list.addItem(item)
        for item in box_rules.items(box_icon):
            rule_list.addItem(item)
        rule_list.setCurrentRow(0)

    fill_rules()
    fit_to_rows(rule_list)
    rules_none = QLabel(tr("series_none",
                           menu=tr("series_record_menu").rstrip("….")))
    rules_none.setObjectName("SettingsHint")
    rules_none.setWordWrap(True)
    rule_add = QPushButton(tr("series_add_word"))
    # A recording rule's priority - which records when the account
    # holds one of two (core/rec_priority.py).
    rule_edit = QPushButton(tr("btn_edit"))
    rule_del = QPushButton(tr("ctx_delete"))
    series_card.shown_if(
        series_card.widget(rules_none, tr("set_card_series")),
        lambda: rule_list.count() == 0)
    series_card.shown_if(
        series_card.widget(rule_list, tr("set_card_series")),
        lambda: rule_list.count() > 0)
    series_card.buttons(rule_add, rule_edit, rule_del)
    if box_rules.active:
        series_card.shown_if(
            series_card.buttons(*box_rules.buttons.values(), search=tr("set_card_series")),
            lambda: box_rules.present)
        series_card.shown_if(series_card.widget(box_rules.status, tr("set_card_series")),
                             lambda: bool(box_rules.status.text()))
        series_card.shown_if(series_card.note(tr("series_by_note")).parentWidget(),
                             lambda: box_rules.marks)
    series_card.note(tr("series_note", days=srules.DAYS))
    series_card.note(tr("series_remind_note"))

    def app_rule() -> dict | None:
        """The app's own recording rule picked, else None (a box's, a
        reminder rule)."""
        item = rule_list.currentItem()
        if item is None or box_rules.current() is not None:
            return None
        rule = win.series_rules.get(item.data(Qt.ItemDataRole.UserRole))
        return rule if rule and srules.action(rule) == srules.RECORD else None

    def rules_sync() -> None:
        rule_del.setEnabled(rule_list.currentItem() is not None)
        rule_edit.setEnabled(app_rule() is not None)
        box_rules.sync()
        series_card.refresh()

    def refill_rules() -> None:
        fill_rules()
        rules_sync()

    def rule_delete() -> None:
        item = rule_list.currentItem()
        if item is None:
            return
        if box_rules.current() is not None:
            box_rules.remove(box_rules.current())
            return
        row = rule_list.row(item)
        win._delete_series_rule(item.data(Qt.ItemDataRole.UserRole))
        fill_rules()
        rule_list.setCurrentRow(min(row, rule_list.count() - 1))
        rules_sync()

    def rule_add_word() -> None:
        if win._record_series(None, "", word=True, parent=d):
            fill_rules()
            rules_sync()
        elif box_rules.active:
            box_rules.load()        # it may have gone to the box

    def rule_edit_one() -> None:
        rule = app_rule()
        if rule is None:
            return
        row = rule_list.currentRow()
        if win._edit_series_rule(rule["id"], parent=d):
            fill_rules()
            rule_list.setCurrentRow(row)
            rules_sync()

    rule_add.clicked.connect(rule_add_word)
    rule_edit.clicked.connect(rule_edit_one)
    rule_del.clicked.connect(rule_delete)
    rule_list.currentRowChanged.connect(lambda _row: rules_sync())
    rules_sync()
    rec.on_visit = box_rules.load
    wake_box = _wake_card(win, d, rec.card(section=2))

    # Downloads to watch without the network (core/downloads.py): their
    # folder and the space they may take - never below the disk's floor.
    dl_box, stored_cap, dl_full_box = _downloads_card(
        win, d, rec.card(tr("set_card_downloads"), section=3))

    from ..core import downloads as dl
    from ..core import rec_wake
    for toggle, read, key in (
            (mp4_box, rec_mp4.enabled, rec_mp4.SETTING), (keep_subs_box, rec_mp4.keep_subs, rec_mp4.SUBS_SETTING),
            (comskip_box, comskip.enabled, comskip.SETTING), (wake_box, rec_wake.enabled, rec_wake.SETTING),
            (dl_full_box, dl.full_speed, dl.FULL_KEY)):
        ctx.shown.add(toggle, partial(read, win.settings), key)
    for size, vkey, ukey in ((rec_max_box, "rec_max_value", "rec_max_unit"),
                             (rec_total_box, "rec_total_value", "rec_total_unit")):
        ctx.shown.add(size, partial(stored_mb, vkey, ukey), vkey, ukey)
    ctx.shown.add(dl_box, stored_cap, dl.CAP_KEY)
    ctx.shown.add(pad_before_box, lambda: srules.padding(win.settings)[0], srules.PAD_BEFORE_KEY)
    ctx.shown.add(pad_after_box, lambda: srules.padding(win.settings)[1], srules.PAD_AFTER_KEY)

    def commit_recording(put, changed: set, final: bool) -> None:
        if mp4_box.isChecked() != rec_mp4.enabled(win.settings):
            put(rec_mp4.SETTING, flag(mp4_box))
        if keep_subs_box.isChecked() != rec_mp4.keep_subs(win.settings):
            put(rec_mp4.SUBS_SETTING, flag(keep_subs_box))
        if comskip_box.isChecked() != comskip.enabled(win.settings):
            put(comskip.SETTING, flag(comskip_box))
        if wake_box.isChecked() != rec_wake.enabled(win.settings):
            put(rec_wake.SETTING, flag(wake_box))
            win.rec.wake_settle()       # set, or taken away, as it says now
        # Compared with what is stored now, so one changed and changed back
        # is written too; a size left as it was keeps its spelling ("2.5" TB).
        if rec_max_box.value() != stored_mb("rec_max_value", "rec_max_unit"):
            val, unit = mb_value(rec_max_box.value())
            put("rec_max_value", val)
            put("rec_max_unit", unit)
        if rec_total_box.value() != stored_mb("rec_total_value", "rec_total_unit"):
            val, unit = mb_value(rec_total_box.value())
            put("rec_total_value", val)
            put("rec_total_unit", unit)
        if dl_box.value() != stored_cap():
            win.downloads.set_cap_gb(dl_box.value() / 1000)
        if dl_full_box.isChecked() != win.downloads.full_speed():
            win.downloads.set_full_speed(dl_full_box.isChecked())
        # Written only once changed here - as built, or as last written:
        # untouched, what is stored stays (0 the default), and a change a
        # paired admin made over the server's API is shown (ctx.shown). A
        # value Settings refused stays this page's to write.
        for skey, box in ((srules.PAD_BEFORE_KEY, pad_before_box),
                          (srules.PAD_AFTER_KEY, pad_after_box)):
            if box.value() != pads_shown[skey] and put(skey, box.value()) is not False:
                pads_shown[skey] = box.value()
    ctx.page_commits["recording"] = commit_recording


def _downloads_card(win, d, c):
    """Settings > Recording's Downloads: where they are saved, the space
    they may take, what they take now, their pace and how they behave. (The
    space's stepper, what gives the stored space in MB, the full speed switch.)"""
    from ..core import downloads as dl
    folder_btn = QPushButton(tr("btn_choose_folder"))
    folder_row = c.row(tr("dl_folder"), folder_btn, win.downloads.folder())

    def pick() -> None:
        path = file_pick.folder(d, tr("dl_choose_folder"), win.downloads.folder())
        if path:
            win.downloads.set_folder(path)
            win._dl_trust()
            folder_row.hint_label.setText(path)

    folder_btn.clicked.connect(pick)

    def stored_cap() -> int:
        return round(dl.cap_gb(win.settings) * 1000)
    cap_mb = stored_cap()
    spin = SizeSpin([0, 5000, 10000, 20000, 25000, 50000, 75000, 100000, 150000, 200000,
                     250000, 500000, 750000, 1_000_000, 2_000_000, 4_000_000],
                    tr("rec_cap_no_limit"), cap_mb)
    spin.setValue(cap_mb)
    box = Stepper(spin, width=spin.widest() + 80)
    box.setAccessibleName(tr("dl_cap"))
    c.row(tr("dl_cap"), box, tr("dl_cap_hint"))
    # Off, a download keeps a calm pace and the next waits a few minutes
    # (core/downloads.py, "The pace").
    full = c.toggle(tr("dl_full_speed"), win.downloads.full_speed(), tr("dl_full_speed_hint"))
    c.note(tr("dl_used", size=format_size(win.downloads.used_bytes())))
    c.note(tr("dl_note"))
    return box, stored_cap, full


def build_casting(ctx: SettingsContext) -> None:
    """Casting: its own page, beside Playback (it was a card there) - how
    long a pause on the TV may be, a rewind buffer kept beside a cast, the
    devices added by address."""
    win, casting = ctx.win, ctx.pages["casting"]
    is_on, flag, nerd_link = ctx.is_on, ctx.flag, ctx.nerd_link
    # Pausing a cast channel records it on this computer until you
    # press play, so this is the one setting that decides how long a
    # pause on the TV may be. It sat under Recording, where nobody
    # casting looks.
    def stored_pause() -> int:
        try:
            return round(float(
                win.settings.value("cast_pause_gb", 4.5) or 4.5) * 1000)
        except (TypeError, ValueError):
            return 4500
    cast_pause_mb = stored_pause()
    cast_grid = [1000, 2000, 3000, 4500, 6000, 8000, 10000, 15000,
                 20000, 30000, 50000]
    cast_spin = GridSpin(cast_grid, lambda v: size_text(v, ""),
                         cast_grid[0], max(cast_grid[-1], cast_pause_mb))
    cast_spin.setValue(max(cast_grid[0], cast_pause_mb))
    cast_pause_box = Stepper(cast_spin, width=cast_spin.widest() + 80)
    c = casting.card(tr("set_card_cast"))
    c.row(tr("cast_pause_label"), cast_pause_box, tr("cast_pause_hint"))
    # Off unless asked for: it is a second connection to the
    # provider, and nearly every account allows one.
    c = casting.card()
    cast_buffer_box = c.toggle(
        tr("set_cast_keep_buffer"), is_on("cast_keep_buffer", "false"),
        tr("set_cast_keep_buffer_hint"))
    win._cast_added_card(casting.card(tr("set_card_cast_added")), nerd_link)
    # This computer as a receiver (mw_cast_rx): off unless turned on.
    cast_rx_commit = win._cast_rx_card(casting.card(tr("set_card_cast_rx")), ctx)
    ctx.shown.add(cast_pause_box, lambda: max(cast_grid[0], stored_pause()), "cast_pause_gb")
    ctx.shown.add(cast_buffer_box, lambda: is_on("cast_keep_buffer", "false"), "cast_keep_buffer")

    def commit_casting(put, changed: set, final: bool) -> None:
        if cast_pause_box.value() != max(cast_grid[0], stored_pause()):
            put("cast_pause_gb", f"{cast_pause_box.value() / 1000:g}")
            win._cast_room_set()                # the cast that runs too
        put("cast_keep_buffer", flag(cast_buffer_box))
        cast_rx_commit(put, changed)
    ctx.page_commits["casting"] = commit_casting


def build_tv(ctx: SettingsContext) -> None:
    """TV mode and what controls it: the 10-foot layout (mw_tv) - opened,
    started with - the remotes and game controllers it reads, and the
    phone as a remote (mw_phone), asked before it records; the remote API
    and Home Assistant are Nerd's (one row leads there). TV mode was a
    section of General, the phone remote only in the View menu."""
    win, d, page = ctx.win, ctx.dialog, ctx.pages["tv"]
    is_on, flag, nerd_link = ctx.is_on, ctx.flag, ctx.nerd_link
    c = page.card(tr("tv_mode"))
    tv_open_btn = QPushButton(tr("tv_open"))
    tv_open_btn.clicked.connect(
        lambda _c=False: (d.accept(), QTimer.singleShot(0, win.enter_tv_mode)))
    c.row(tr("tv_mode"), tv_open_btn, tr("tv_mode_hint"),
          search="tv 10-foot sofa couch remote htpc fullscreen kodi")
    tv_start_box = c.toggle(tr("tv_start_in"), is_on("tv_mode_start", "false"),
                            tr("tv_start_hint"))
    tv_inputs_box = c.toggle(tr("tv_inputs"), is_on("tv_inputs", "true"),
                             tr("tv_inputs_hint"))
    tv_found = QLabel(win.tv_inputs_text())
    tv_found.setWordWrap(True)
    c.row(tr("tv_inputs_found"), tv_found, tr("tv_inputs_found_hint"),
          search="lirc gamepad controller joystick cec remote evdev sdl")
    # The phone as a remote: its window (turned on there, the code, a new
    # address), and whether a recording it starts is asked about first -
    # the phone's "Don't show this again" turns that off, and this is the
    # way back.
    from .mw_phone_rec import REC_ASK_KEY
    c = page.card(tr("phone_title"))
    phone_btn = QPushButton(tr("common_open"))
    phone_btn.setAccessibleName(tr("phone_menu"))
    phone_btn.clicked.connect(
        lambda _c=False: (d.accept(), QTimer.singleShot(0, win.open_phone_remote)))
    c.row(tr("phone_title"), phone_btn, tr("set_phone_hint"),
          search="phone mobile remote qr code browser")
    rec_ask_box = c.toggle(tr("set_phone_rec_ask"), is_on(REC_ASK_KEY, "true"),
                           tr("set_phone_rec_ask_hint"))
    nerd_link(c, "set_link_remote",
              [tr("nerd_card_remote"), tr("nerd_card_hooks"), tr("nerd_card_mqtt"),
               tr("nerd_card_server")], "serve")

    switches = (("tv_mode_start", tv_start_box, "false"),
                ("tv_inputs", tv_inputs_box, "true"),
                (REC_ASK_KEY, rec_ask_box, "true"))
    for key, box, default in switches:
        ctx.shown.add(box, partial(is_on, key, default), key)

    def commit_tv(put, changed: set, final: bool) -> None:
        # Written once switched: an untouched window stores nothing.
        for key, box, default in switches:
            if box.isChecked() != is_on(key, default):
                put(key, flag(box))
    ctx.page_commits["tv"] = commit_tv
