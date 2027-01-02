"""Whether a walk saw its folder whole (core/whole_listing.py)."""
import os

from dopeiptv.core import whole_listing as wl

HERE, DRIVE = wl.Place(1, "/"), wl.Place(2, "/mnt/nas")


def test_where_a_folder_is(tmp_path):
    at = wl.place(str(tmp_path))
    assert at is not None and at.dev == os.stat(tmp_path).st_dev and os.path.ismount(at.mount)
    gone = str(tmp_path / "no" / "folder")
    assert wl.place(gone) is None and wl.mount_of(gone) == at.mount
    (tmp_path / "file").write_bytes(b"")
    assert wl.place(str(tmp_path / "file")) is None
    assert wl.moved_away(gone, at.mount) and wl.moved_away(gone, "")
    assert not wl.moved_away(gone, "/mnt/nas")


def test_a_walk_counts_only_on_the_file_system_of_the_last_one():
    assert wl.same(DRIVE, DRIVE, "/mnt/nas", ["a"], [])             # emptied by the person
    assert wl.same(DRIVE, DRIVE, "", ["a"], [])                     # never told where
    assert not wl.same(None, None, "/mnt/nas")
    assert not wl.same(DRIVE, None, "/mnt/nas")                     # gone in the middle of it
    assert not wl.same(DRIVE, HERE, "/mnt/nas")
    assert not wl.same(HERE, HERE, "/mnt/nas", ["a", "b"], [])      # its empty mount point
    assert not wl.same(HERE, HERE, "/mnt/nas", ["a", "b"], ["c"])
    assert wl.same(HERE, HERE, "/mnt/nas", ["a", "b"], ["b"])       # moved to this disk
    assert wl.same(HERE, HERE, "/mnt/nas", [], [])                  # nothing to lose
    assert wl.same(wl.Place(7, "/mnt/nas"), wl.Place(7, "/mnt/nas"), "/mnt/nas", ["a"], [])
