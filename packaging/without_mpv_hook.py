"""Run first in a bundle made with DOPE_WITHOUT_MPV (packaging/own_player.py):
the app then starts no mpv and no ffmpeg, not even the computer's own."""
import os

os.environ["DOPE_WITHOUT_MPV"] = "1"
