"""The wheel carries the app's own player (player/): its library and its
binding beside the package, so the wheel is one system's. The rest of the
package is described in pyproject.toml.

DOPEPLAYER_DIR names a built one (packaging/own_player.py; release.yml, with
DOPEIPTV_WHEEL_FOR the package it is for); without it the player is built
here with this computer's own cargo.
"""
import os
import shutil
import sys

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.dist import Distribution

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "packaging"))
import own_player  # noqa: E402

FOR = os.environ.get("DOPEIPTV_WHEEL_FOR") or own_player.this_target()


class WithPlayer(build_py):
    def run(self):
        super().run()
        if self.editable_mode:
            return                      # a checkout plays with player/target/release (core/host_libs.py)
        system = own_player.TARGETS[FOR][1]
        files = own_player.files(system)
        if files is None:
            out = os.path.join(ROOT, "player", "target", "wheel")
            own_player.build(out, [], own_cargo=True, glibc=False)
            os.environ["DOPEPLAYER_DIR"] = os.path.join(out, FOR)
            files = own_player.files(system)
        for path in files:
            shutil.copyfile(path, os.path.join(self.build_lib, os.path.basename(path)))


class OneSystem(bdist_wheel):
    def get_tag(self):
        if os.environ.get("DOPEIPTV_WHEEL_FOR"):
            return "py3", "none", own_player.TARGETS[FOR][2]
        return "py3", "none", super().get_tag()[2]


class Binary(Distribution):
    def has_ext_modules(self):
        return True


setup(distclass=Binary, cmdclass={"build_py": WithPlayer, "bdist_wheel": OneSystem})
