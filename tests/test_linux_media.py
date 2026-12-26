"""The Linux packages' own mpv and FFmpeg (packaging/linux-media/build.sh):
current releases built from pinned sources on the oldest system the packages
run on, against its libva, so they take the host's libva and GPU driver
(issue #56) - and the release build bundles those, never the build host's.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from tests import workflows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "packaging", "linux-media", "build.sh")
DEPS = os.path.join(ROOT, "packaging", "linux-media", "deps.txt")
REQS = os.path.join(ROOT, "packaging", "requirements-media.txt")
PINS = os.path.join(ROOT, "packaging", "build-inputs.json")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _linux_job() -> str:
    wf = workflows.read("release.yml")
    return wf[wf.index("\n  linux-bundle:\n"):wf.index("\n  macos-dmg:\n")]


def test_every_source_is_a_pinned_one():
    pins = json.loads(_read(PINS))
    src = _read(BUILD)
    for name in ("ffmpeg-source", "dav1d-source", "libdrm-source"):
        entry = pins["inputs"][name]
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), name
        assert all(s["url"].startswith("https://") for s in entry["sources"]), name
        assert f'"$PINS" fetch {name} ' in src, name
    for name in ("nv-codec-headers", "libplacebo", "mpv"):
        entry = pins["git"][name]
        commits = entry.get("tags") or {entry["tag"]: entry["commit"]}
        assert all(re.fullmatch(r"[0-9a-f]{40}", c) for c in commits.values()), name
        assert entry["url"].startswith("https://"), name
        assert f"clone {name} " in src, name
    # A cloned tree is checked against the commit its tag must be, and a clone
    # that fails is tried again: both build_inputs.clone's.
    assert 'python3 -I "$PINS" clone "$name" "$dir" --tag "$(pin "$name")" "$@"' in src
    assert 'clone libplacebo "$WORK/libplacebo" --submodules' in src and "git clone" not in src
    # Nothing comes from anywhere else: no download but through the pins.
    assert "curl " not in src and "wget " not in src


def test_the_build_tools_are_pinned_with_their_hashes():
    reqs = [ln for ln in _read(REQS).replace("\\\n", " ").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]
    assert {ln.split("==")[0].strip() for ln in reqs} == {"meson", "ninja"}
    for ln in reqs:
        assert re.search(r"==\d", ln) and re.search(r"--hash=sha256:[0-9a-f]{64}", ln), ln
    assert '--require-hashes -r "$ROOT/packaging/requirements-media.txt"' in _read(BUILD)


def test_ffmpeg_is_built_against_the_systems_libva_and_never_its_own():
    src = _read(BUILD)
    deps = [ln.strip() for ln in _read(DEPS).splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]
    assert "libva-dev" in deps and "libvdpau-dev" in deps
    # No libva is built here, and the build stops if one lands in PREFIX.
    assert "libva" not in json.loads(_read(PINS))["inputs"]
    assert 'ls "$PREFIX"/lib/libva*.so*' in src and "the packages must take the host's" in src
    # The hardware decoders "On - safe" picks from are checked built in.
    for flag in ("--enable-vaapi", "--enable-vdpau", "--enable-nvdec", "--enable-ffnvcodec"):
        assert flag in src, flag
    assert "for h in vaapi vdpau cuda; do" in src
    for opt in ("-Dvaapi=enabled", "-Dvdpau=enabled", "-Dcuda-hwaccel=enabled"):
        assert opt in src, opt


def test_what_the_app_relies_on_is_checked_in_the_build():
    src = _read(BUILD)
    # Teletext (core/teletext_subs), AV1, a cast's H.264, https and SRT
    # streams, DASH, and mpv's ytdl hook (Lua).
    for needle in ("--enable-libzvbi", "--enable-libdav1d", "--enable-libx264",
                   "--enable-gnutls", "--enable-libsrt", "--enable-libxml2", "-Dlua=lua5.2",
                   "libzvbi_teletextdec", " libdav1d ", " libx264 ",
                   "for proto in https tls srt rtmp udp rtp; do", "for demuxer in hls dash mpegts; do"):
        assert needle in src, needle
    # The libraries find each other in the bundle as here.
    assert "patchelf --set-rpath '$ORIGIN'" in src


def test_the_script_is_valid_shell():
    subprocess.run(["bash", "-n", BUILD], check=True)


def test_the_release_bundles_the_built_ones_never_the_hosts():
    job = _linux_job()
    step = job.split("- name: System deps (", 1)[1].split("- name: ", 1)[0]
    tools = re.search(r'tools="([^"]*)"', step).group(1).split()
    for host_media in ("mpv", "libmpv-dev", "ffmpeg", "libmpv2", "libmpv1"):
        assert host_media not in tools, host_media
    assert "packaging/linux-media/deps.txt" in step
    build = job.index('bash packaging/linux-media/build.sh "$RUNNER_TEMP/media-prefix"')
    take = job.index('echo "DOPEIPTV_LIBMPV_DIR=$P/lib" >> "$GITHUB_ENV"')
    assert build < take < job.index("pyinstaller --noconfirm dopeiptv.spec")
    assert 'echo "DOPEIPTV_FFMPEG=$P/bin/ffmpeg" >> "$GITHUB_ENV"' in job
    # Never from a cache (tests/test_ci_apt_cache.py holds every workflow to it).
    assert "actions/cache" not in job


def test_the_spec_takes_that_libmpv_and_ffmpeg_alone(tmp_path, monkeypatch):
    spec = _read(os.path.join(ROOT, "dopeiptv.spec"))
    head = spec[:spec.index("sys.path.insert(0, os.path.join(SPECPATH")]
    assert "binaries += _find_libmpv() + _find_ffmpeg()" in spec
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "libmpv.so.2").write_bytes(b"\x7fELF")
    ff = tmp_path / "ffmpeg"
    ff.write_bytes(b"\x7fELF")
    monkeypatch.setenv("DOPEIPTV_LIBMPV_DIR", str(lib))
    monkeypatch.setenv("DOPEIPTV_FFMPEG", str(ff))
    ns: dict = {"__name__": "spec"}
    exec(compile(head.replace("from PyInstaller.utils.hooks import collect_data_files", ""),
                 "dopeiptv.spec", "exec"), ns)
    if not __import__("sys").platform.startswith("linux"):
        return
    ns["_libmpv_dep_binaries"] = lambda path: []
    got = ns["_find_libmpv"]()
    assert len(got) == 1 and os.path.basename(got[0][0]) == "libmpv.so.2"
    assert ns["_find_ffmpeg"]() == [(str(ff), ".")]
    # One named that is not there stops the build, never a quiet fallback.
    monkeypatch.setenv("DOPEIPTV_LIBMPV_DIR", str(tmp_path / "nowhere"))
    try:
        ns["_find_libmpv"]()
    except SystemExit:
        pass
    else:
        raise AssertionError("a missing libmpv was not refused")


def test_swedish_text_fix_is_built_into_both_linux_players():
    name = "mpv-swedish-subs.patch"
    assert f'git -C "$WORK/mpv" apply "$ROOT/packaging/linux-media/{name}"' in _read(BUILD)
    manifest = _read(os.path.join(ROOT, "packaging", "flatpak", "io.github.slimture.dopeIPTV.yaml"))
    assert f"path: ../linux-media/{name}" in manifest
    assert os.path.isfile(os.path.join(ROOT, "packaging", "linux-media", name))


def test_the_release_job_installs_no_libdisplay_info_either():
    step = _linux_job().split("- name: System deps (", 1)[1].split("- name: ", 1)[0]
    assert "libdisplay-info-dev" not in step


def test_zero_copy_is_built_in_and_takes_no_libdrm_of_its_own():
    """VA-API's zero-copy (DMA-BUF interop) and VA-API on the GPU's render
    node: libdrm's headers alone, the library deleted, mpv's one-line patch
    applied (the Flatpak takes the same), each checked in the build."""
    src = _read(BUILD)
    assert 'rm -f "$DRM_HEADERS"/lib/libdrm*.so*' in src
    assert 'PKG_CONFIG_PATH="$PKG_CONFIG_PATH:$DRM_HEADERS/lib/pkgconfig"' in src
    assert 'git -C "$WORK/mpv" apply "$ROOT/packaging/linux-media/mpv-vaapi-drm.patch"' in src
    assert "-Dvaapi-drm=enabled" in src
    assert "for sym in VAAPI VAAPI_DRM DMABUF_INTEROP_GL VDPAU CUDA_HWACCEL CUDA_INTEROP; do" in src
    assert 'has "$needed" "libdrm"' in src and 'ls "$PREFIX"/lib/libdrm*.so*' in src
    # No libdisplay-info on either build host: with it mpv builds its whole
    # DRM output and links libdrm (the aarch64 build, on 24.04, did once).
    deps = _read(DEPS)
    assert "libdisplay-info" not in deps
    # The headers are built after FFmpeg and libplacebo, which link this
    # system's libdrm as before.
    assert src.index('say "libdrm') > src.index('say "libplacebo"') > src.index('say "FFmpeg"')
    patch = _read(os.path.join(ROOT, "packaging", "linux-media", "mpv-vaapi-drm.patch"))
    removed = [ln for ln in patch.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    added = [ln for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert removed == ["-    get_option('vaapi-drm').require(libva.found() and features['drm']))"]
    assert added == ["+    get_option('vaapi-drm').require(libva.found() and drm.found()))"]
