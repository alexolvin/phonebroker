"""Unit tests for the media module (push_media + cleanup)."""

from unittest.mock import call, patch

import pytest

from phonebroker import media
from phonebroker.exceptions import ADBError


class _FakeTime:
    """Monotonic clock that only advances inside sleep()."""

    def __init__(self):
        self._now = 0.0

    def monotonic(self):
        return self._now

    def sleep(self, s):
        self._now += s


def test_media_dir():
    assert media.media_dir("abc123") == "/sdcard/DCIM/Camera/phonebroker/abc123"


@patch("phonebroker.media.time", _FakeTime())
@patch("phonebroker.media.adb")
def test_push_files_success_first_method(mock_adb):
    """The first configured method (b1) works → returned immediately."""
    mock_adb.list_media_by_relative_path.return_value = ["a.jpg", "b.png"]

    pushed, method, attempts = media.push_files(
        "lease1", [("a.jpg", b"img1"), ("b.png", b"img2")]
    )

    assert pushed == ["a.jpg", "b.png"]
    assert method == "b1"
    assert attempts == []
    mock_adb.mkdir.assert_called_once_with("/sdcard/DCIM/Camera/phonebroker/lease1")
    assert mock_adb.push_file.call_count == 2


@patch("phonebroker.media.time", _FakeTime())
@patch("phonebroker.media.adb")
def test_push_files_tries_next_method(mock_adb):
    """b1 fails (not indexed in time), b2 works → b2 is returned, b1 logged."""
    mock_adb.find_media_provider_package.return_value = "com.android.providers.media"
    mock_adb._adb_shell.return_value = ""

    calls = {"n": 0}

    def fake_list(prefix, **kwargs):
        calls["n"] += 1
        # b1 polls fail; b2's check succeeds
        return [] if calls["n"] <= 20 else ["a.jpg"]

    mock_adb.list_media_by_relative_path.side_effect = fake_list

    pushed, method, attempts = media.push_files("lease1", [("a.jpg", b"img")])

    assert pushed == ["a.jpg"]
    assert method == "b2"
    assert len(attempts) == 1
    assert attempts[0].startswith("b1")


@patch("phonebroker.media.time", _FakeTime())
@patch("phonebroker.media.adb")
def test_push_files_all_fail_raises(mock_adb):
    """No method works → ADBError with an attempts table."""
    mock_adb.find_media_provider_package.return_value = None  # b2 error
    mock_adb._adb_shell.return_value = ""
    mock_adb.list_media_by_relative_path.return_value = []  # all checks fail

    with pytest.raises(ADBError) as exc:
        media.push_files("lease1", [("a.jpg", b"img")])

    msg = str(exc.value)
    for m in ("b1", "b2"):
        assert m in msg


@patch("phonebroker.media.adb")
def test_push_files_tries_last_working_first(mock_adb, tmp_path):
    """A previously working method (persisted in DB) is tried first."""
    from phonebroker import db

    conn = db.get_connection(tmp_path / "t.db")
    db.init_db(conn)
    db.set_setting(conn, "media_register_method", "b2")
    conn.commit()

    mock_adb.find_media_provider_package.return_value = "com.android.providers.media"
    mock_adb._adb_shell.return_value = ""
    mock_adb.list_media_by_relative_path.return_value = ["a.jpg"]  # any check passes

    pushed, method, attempts = media.push_files(
        "lease1", [("a.jpg", b"img")], conn=conn
    )
    conn.close()

    # b2 is persisted as last-working → tried before auto → no failed attempts
    assert method == "b2"
    assert attempts == []


@patch("phonebroker.media.adb")
def test_push_files_sanitizes_path_traversal(mock_adb):
    """Filenames with path components are reduced to the basename."""
    mock_adb.list_media_by_relative_path.return_value = ["passwd"]

    pushed, _, _ = media.push_files("lease1", [("/etc/passwd", b"img")])

    assert pushed == ["passwd"]
    remote_path = mock_adb.push_file.call_args[0][1]
    assert remote_path == "/sdcard/DCIM/Camera/phonebroker/lease1/passwd"


@patch("phonebroker.media.adb")
def test_push_files_empty_filename_gets_fallback(mock_adb):
    """An empty filename gets a generated name."""
    mock_adb.list_media_by_relative_path.return_value = ["file_1.jpg"]

    pushed, _, _ = media.push_files("lease1", [("", b"img")])
    assert pushed == ["file_1.jpg"]


@patch("phonebroker.media.adb")
def test_cleanup_media(mock_adb):
    """cleanup_media deletes MediaStore entries by relative_path (user 0 + 999), then the dirs."""
    mock_adb.delete_media_by_relative_path.return_value = 2
    media.cleanup_media("lease1")

    rel = "DCIM/Camera/phonebroker/lease1/"
    # MediaStore entries are pruned for user 0 (default) and user 999 (secondary).
    assert mock_adb.delete_media_by_relative_path.call_args_list == [
        call(rel),
        call(rel, user_id=999),
    ]
    # The on-device dir is removed for both users.
    assert mock_adb.delete_dir.call_args_list == [
        call("/sdcard/DCIM/Camera/phonebroker/lease1"),
        call("/storage/emulated/999/DCIM/Camera/phonebroker/lease1"),
    ]


@patch("phonebroker.media.adb")
def test_cleanup_media_degrades_gracefully(mock_adb):
    """cleanup_media does not raise if the phone is offline."""
    mock_adb.delete_media_by_relative_path.side_effect = ADBError("cmd", 1, "offline")
    media.cleanup_media("lease1")  # should not raise
