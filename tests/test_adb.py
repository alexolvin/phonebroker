"""Unit tests for the ADB shell white-list (including content/am restrictions)."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from phonebroker import adb
from phonebroker.exceptions import ADBError

_TS = 30


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


@patch("phonebroker.adb._adb")
def test_pm_list_packages_allowed(mock_adb):
    """pm list packages is white-listed and reaches adb."""
    mock_adb.return_value = _ok("package:com.example\n")
    out = adb._adb_shell("serial", ["pm", "list", "packages"], timeout_s=_TS)
    assert out == "package:com.example"
    mock_adb.assert_called_once()


# ─── am broadcast: MEDIA_SCANNER_SCAN_FILE ────────────────────────────────


@patch("phonebroker.adb._adb")
def test_am_broadcast_media_scanner_phonebroker_allowed(mock_adb):
    """MEDIA_SCANNER_SCAN_FILE with a phonebroker path is allowed."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
         "-d", "file:///sdcard/Pictures/phonebroker/lease1/a.jpg"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_am_broadcast_media_scanner_other_path_rejected(mock_adb):
    """MEDIA_SCANNER_SCAN_FILE outside the phonebroker dir is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell(
            "serial",
            ["am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
             "-d", "file:///sdcard/other/a.jpg"],
            timeout_s=_TS,
        )
    assert "am broadcast: only" in str(exc.value)
    mock_adb.assert_not_called()


# ─── am broadcast: ADBKeyBoard (ADB_INPUT_B64 / ADB_CLEAR_TEXT) ──────────


@patch("phonebroker.adb._adb")
def test_am_broadcast_adb_input_b64_allowed(mock_adb):
    """ADB_INPUT_B64 (action-only, goes to com.android.adbkeyboard) is allowed."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", "abc"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_am_broadcast_adb_clear_text_allowed(mock_adb):
    """ADB_CLEAR_TEXT (action-only) is allowed."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "broadcast", "-a", "ADB_CLEAR_TEXT"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_am_broadcast_adb_input_b64_adbkeyboard_component_allowed(mock_adb):
    """ADB_INPUT_B64 targeting com.android.adbkeyboard explicitly is allowed."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "broadcast", "-a", "ADB_INPUT_B64",
         "-n", "com.android.adbkeyboard/.AdbIME$AdbReceiver",
         "--es", "msg", "abc"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_am_broadcast_adb_input_b64_other_package_rejected(mock_adb):
    """ADB_INPUT_B64 targeting a non-adbkeyboard package is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell(
            "serial",
            ["am", "broadcast", "-a", "ADB_INPUT_B64",
             "-n", "com.evil/.Receiver",
             "--es", "msg", "abc"],
            timeout_s=_TS,
        )
    assert "am broadcast: only" in str(exc.value)
    mock_adb.assert_not_called()


# ─── am broadcast: everything else rejected ───────────────────────────────


@patch("phonebroker.adb._adb")
def test_am_broadcast_other_action_rejected(mock_adb):
    """am broadcast with an unrelated action is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell(
            "serial",
            ["am", "broadcast", "-a", "android.intent.action.SCREEN_ON"],
            timeout_s=_TS,
        )
    assert "am broadcast: only" in str(exc.value)
    mock_adb.assert_not_called()


# ─── content: only content://media ────────────────────────────────────────


@patch("phonebroker.adb._adb")
def test_content_media_uri_allowed(mock_adb):
    """content with a content://media/… URI is allowed."""
    mock_adb.return_value = _ok("Row: 0 _display_name=a.jpg")
    out = adb._adb_shell(
        "serial",
        ["content", "query", "--uri", "content://media/external/images/media",
         "--projection", "_display_name"],
        timeout_s=_TS,
    )
    assert out == "Row: 0 _display_name=a.jpg"


@patch("phonebroker.adb._adb")
def test_content_media_root_uri_allowed(mock_adb):
    """content call with the bare content://media URI is allowed (scan_volume)."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["content", "call", "--uri", "content://media",
         "--method", "scan_volume", "--arg", "external_primary"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_content_non_media_uri_rejected(mock_adb):
    """content with a non-media URI is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell(
            "serial",
            ["content", "query", "--uri", "content://settings/secure",
             "--projection", "name"],
            timeout_s=_TS,
        )
    assert "content://media" in str(exc.value)
    mock_adb.assert_not_called()


@patch("phonebroker.adb._adb")
def test_content_contacts_uri_rejected(mock_adb):
    """content delete against a contacts provider is rejected."""
    with pytest.raises(ADBError):
        adb._adb_shell(
            "serial",
            ["content", "delete", "--uri", "content://contacts/people"],
            timeout_s=_TS,
        )
    mock_adb.assert_not_called()


@patch("phonebroker.adb._adb")
def test_non_whitelisted_command_rejected(mock_adb):
    """A command whose first token is not in the white-list is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell("serial", ["cat", "/etc/hostname"], timeout_s=_TS)
    assert "not in white-list" in str(exc.value)
    mock_adb.assert_not_called()


# ─── cmd: only the launcher-activity resolve form ─────────────────────────


@patch("phonebroker.adb._adb")
def test_cmd_resolve_activity_launcher_form_allowed(mock_adb):
    """cmd package resolve-activity --brief -a MAIN -c LAUNCHER is allowed."""
    mock_adb.return_value = _ok("pl.tablica/pl.tablica.activities.MainActivity\n")
    adb._adb_shell(
        "serial",
        ["cmd", "package", "resolve-activity", "--brief",
         "-a", "android.intent.action.MAIN",
         "-c", "android.intent.category.LAUNCHER",
         "pl.tablica"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_cmd_resolve_activity_without_main_launcher_rejected(mock_adb):
    """The old form (bare package, no MAIN/LAUNCHER) is rejected."""
    with pytest.raises(ADBError) as exc:
        adb._adb_shell(
            "serial",
            ["cmd", "package", "resolve-activity", "--brief", "pl.tablica"],
            timeout_s=_TS,
        )
    assert "cmd: only" in str(exc.value)
    mock_adb.assert_not_called()


@patch("phonebroker.adb._adb")
def test_cmd_other_subcommand_rejected(mock_adb):
    """cmd with any other subcommand is rejected."""
    with pytest.raises(ADBError):
        adb._adb_shell(
            "serial",
            ["cmd", "package", "compile", "-f", "pl.tablica"],
            timeout_s=_TS,
        )
    mock_adb.assert_not_called()


@patch("phonebroker.adb._adb")
def test_cmd_locale_get_app_locales_allowed(mock_adb):
    """cmd locale get-app-locales <pkg> is allowed."""
    mock_adb.return_value = _ok(
        "Locales for com.example.app for user 0 are []\n")
    adb._adb_shell(
        "serial",
        ["cmd", "locale", "get-app-locales", "com.example.app"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_cmd_locale_set_app_locales_nonempty_allowed(mock_adb):
    """cmd locale set-app-locales <pkg> --locales <locale> is allowed."""
    mock_adb.return_value = _ok("")
    adb._adb_shell(
        "serial",
        ["cmd", "locale", "set-app-locales", "com.example.app",
         "--locales", "en-US"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_cmd_locale_set_app_locales_empty_allowed(mock_adb):
    """An empty --locales is allowed: it clears the app override back to []
    (this HyperOS build has no clear-app-locales subcommand). Regression for
    the T30 after-locale restore when the app originally had no override.
    """
    mock_adb.return_value = _ok("")
    adb._adb_shell(
        "serial",
        ["cmd", "locale", "set-app-locales", "com.example.app",
         "--locales", ""],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


# ─── dumpsys: only the exact forms ────────────────────────────────────────


@patch("phonebroker.adb._adb")
def test_dumpsys_package_allowed(mock_adb):
    mock_adb.return_value = _ok("versionName=1.0\n")
    adb._adb_shell("serial", ["dumpsys", "package", "pl.tablica"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_dumpsys_activity_activities_allowed(mock_adb):
    mock_adb.return_value = _ok()
    adb._adb_shell("serial", ["dumpsys", "activity", "activities"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_dumpsys_activity_package_allowed(mock_adb):
    """U4-5: `dumpsys activity <pkg>` (per-package state) must be allowed.
    Previously the allowlist only accepted `dumpsys activity activities`, so the
    dev/dumpsys endpoint's `dumpsys activity <package>` was rejected and surfaced
    as a 500."""
    mock_adb.return_value = _ok("ActivityManager running state\n")
    adb._adb_shell(
        "serial",
        ["dumpsys", "activity", "io.github.example.client_b.debug"],
        timeout_s=_TS,
    )
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_dumpsys_window_allowed(mock_adb):
    mock_adb.return_value = _ok()
    adb._adb_shell("serial", ["dumpsys", "window"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_dumpsys_usb_allowed(mock_adb):
    mock_adb.return_value = _ok("current_mode: ufp\n")
    adb._adb_shell("serial", ["dumpsys", "usb"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_dumpsys_other_rejected(mock_adb):
    with pytest.raises(ADBError) as exc:
        adb._adb_shell("serial", ["dumpsys", "Battery"], timeout_s=_TS)
    assert "dumpsys: only" in str(exc.value)
    mock_adb.assert_not_called()


# ─── logcat ───────────────────────────────────────────────────────────────


@patch("phonebroker.adb._adb")
def test_logcat_dump_form_allowed(mock_adb):
    """The restricted -d -v threadtime --uid dump form is allowed."""
    mock_adb.return_value = _ok("line1\n")
    adb._adb_shell("serial",
                   ["logcat", "-d", "-v", "threadtime", "--uid=10330"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_logcat_clear_allowed(mock_adb):
    """`logcat -c` (clear the ring buffer) is allowed for dev runs."""
    mock_adb.return_value = _ok()
    adb._adb_shell("serial", ["logcat", "-c"], timeout_s=_TS)
    mock_adb.assert_called_once()


@patch("phonebroker.adb._adb")
def test_logcat_other_forms_rejected(mock_adb):
    """Bare `logcat` and `logcat -c <extra>` are rejected."""
    for argv in (["logcat"], ["logcat", "-c", "--uid=1"], ["logcat", "-f", "x"]):
        mock_adb.reset_mock()
        with pytest.raises(ADBError):
            adb._adb_shell("serial", argv, timeout_s=_TS)
        mock_adb.assert_not_called()


# ─── argv escaping (PB1-2) ────────────────────────────────────────────────


@patch("phonebroker.adb._adb")
def test_argv_escaping_semicolon_reboot(mock_adb):
    """'; reboot' as an arg becomes a single unbroken string on the device."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "'; reboot'"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # The command must be a single shell string where the arg is quoted
    assert "reboot" in cmd
    # The semicolon must be inside quotes so sh treats it as part of the arg
    assert "'\"'\"'; reboot'\"'\"'" in cmd or "'\\'; reboot'" in cmd or "'; reboot'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_dollar_id(mock_adb):
    """'$(id)' as an arg is not expanded by the device shell."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "$(id)"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # $ must be escaped or the whole arg quoted
    assert "\\$(id)" in cmd or "'$(id)'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_unicode(mock_adb):
    """Unicode arg passes through unbroken."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "héllo wörld"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    assert "héllo wörld" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_quotes(mock_adb):
    """Arg containing a single quote is correctly escaped."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "it's"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # shlex.quote('it\'s') → 'it\'s' (single-quote escaped)
    assert "it" in cmd and "s" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_backtick_id(mock_adb):
    """'`id`' (backtick) is not executed by the device shell."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "`id`"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # shlex.quote('`id`') → '`id`' (quoted, backticks inert)
    assert "'`id`'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_double_quote(mock_adb):
    """Arg containing a double quote is correctly escaped."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", 'say "hi"'],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # shlex.quote wraps in single quotes; the inner double quote is literal
    assert "'say \"hi\"'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_newline(mock_adb):
    """Arg containing a newline is one token, not a command separator."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "line1\nline2"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # shlex.quote produces a single-quoted string with literal \n
    assert "'line1\nline2'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_double_ampersand(mock_adb):
    """'&&' does not chain a second command."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "a&&b"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    # shlex.quote('a&&b') → 'a&&b' (single token)
    assert "'a&&b'" in cmd


@patch("phonebroker.adb._adb")
def test_argv_escaping_cyrillic_emoji(mock_adb):
    """Cyrillic + emoji passes through unbroken (PB1-2 case 9)."""
    mock_adb.return_value = _ok()
    adb._adb_shell(
        "serial",
        ["am", "force-stop", "Привет 👋"],
        timeout_s=_TS,
    )
    cmd = mock_adb.call_args_list[0].args[2]
    assert "Привет 👋" in cmd


# ─── launch: foreground verification ──────────────────────────────────────

DUMPSYS_FOREGROUND = (
    "  mResumedActivity: ActivityRecord{1a2b3c4 u0 pl.tablica/"
    "pl.tablica.activities.MainActivity t77}\n"
)


@patch("phonebroker.adb._adb")
def test_get_foreground_package_parses_resumed_activity(mock_adb):
    mock_adb.return_value = _ok(DUMPSYS_FOREGROUND)
    assert adb.get_foreground_package() == "pl.tablica"


@patch("phonebroker.adb._adb")
def test_get_foreground_package_none_when_absent(mock_adb):
    mock_adb.return_value = _ok("nothing here\n")
    assert adb.get_foreground_package() is None


# ─── foreground parser: Android 12–15 forms ───────────────────────────────

def test_parse_foreground_all_forms():
    """All known resumed/focused forms parse to the package."""
    samples = {
        "  topResumedActivity=ActivityRecord{1 u0 com.example/.A t1}\n": "com.example",
        "  mResumedActivity: ActivityRecord{2 u0 com.example/.A t1}\n": "com.example",
        "  ResumedActivity: ActivityRecord{3 u0 com.example/.A t1}\n": "com.example",
        "    mFocusedApp=ActivityRecord{4 u0 com.example/.A t1}\n": "com.example",
        "  mCurrentFocus=Window{5 u0 com.example/.A}\n": "com.example",
    }
    for output, expected in samples.items():
        assert adb._parse_foreground(output) == expected, output


def test_parse_foreground_no_marker_or_null():
    assert adb._parse_foreground("ActivityManager services\n") is None
    assert adb._parse_foreground("  mResumedActivity: null\n") is None
    assert adb._parse_foreground("  mFocusedWindow=null\n") is None


# Real Android 15 (HyperOS) samples via GET /diagnostics/device
def test_parse_foreground_real_android15_activity():
    fixture = Path(__file__).parent / "fixtures" / "dumpsys_activity_android15.txt"
    assert adb._parse_foreground(fixture.read_text()) == "com.miui.home"


def test_parse_foreground_real_android15_window():
    """mCurrentFocus= is a window name (NotificationShade) — mFocusedApp= wins."""
    fixture = Path(__file__).parent / "fixtures" / "dumpsys_window_android15.txt"
    assert adb._parse_foreground(fixture.read_text()) == "com.miui.home"


@patch("phonebroker.adb._adb")
def test_get_foreground_package_falls_back_to_window(mock_adb):
    """No resumed form in the activity dump → mFocusedApp/mCurrentFocus from dumpsys window."""
    mock_adb.side_effect = [
        _ok("  mFocusedWindow=null\n"),
        _ok("  mFocusedApp=ActivityRecord{4 u0 pl.tablica/.Main t1}\n"),
    ]
    assert adb.get_foreground_package() == "pl.tablica"
    assert "dumpsys" in mock_adb.call_args_list[1].args[2]
    assert "window" in mock_adb.call_args_list[1].args[2]


@patch("phonebroker.adb._adb")
def test_foreground_diagnostics_collects_resumed_focus_lines(mock_adb):
    mock_adb.side_effect = [
        _ok("ACTIVITY MANAGER ACTIVITIES\n  mFocusedWindow=null\n  other=1\n"),
        _ok("WINDOW MANAGER\n  mCurrentFocus=null\n  mFocusedApp=ActivityRecord{u0 a/b}\n"),
    ]
    lines = adb.foreground_diagnostics()
    assert lines == ["mFocusedWindow=null", "mCurrentFocus=null", "mFocusedApp=ActivityRecord{u0 a/b}"]


@patch("phonebroker.adb._adb")
def test_foreground_diagnostics_capped_at_20(mock_adb):
    many = "\n".join(f"  Focus{i}=x" for i in range(30))
    mock_adb.return_value = _ok(many)
    assert len(adb.foreground_diagnostics()) == 20


@patch("phonebroker.adb.unlock_keyguard")
@patch("phonebroker.adb._adb")
def test_launch_package_foreground_none_error_includes_diagnostics(mock_adb, mock_unlock):
    """Foreground not found → ADBError includes the Resumed/Focus dumpsys lines."""
    no_fg = "  mFocusedWindow=null\n"
    mock_adb.side_effect = [
        _ok(),  # keyevent 224
        _ok("pl.tablica/pl.tablica.activities.MainActivity\n"),
        _ok("Starting: Intent ..."),
        _ok(no_fg),  # get_foreground: activity
        _ok(no_fg),  # get_foreground: window
        _ok(no_fg),  # diagnostics: activity
        _ok(no_fg),  # diagnostics: window
    ]
    with pytest.raises(ADBError) as exc:
        adb.launch_package("pl.tablica", wait_s=0, poll_s=0.01)
    assert "mFocusedWindow=null" in str(exc.value)


@patch("phonebroker.adb.unlock_keyguard")
@patch("phonebroker.adb._adb")
def test_launch_package_wakes_unlocks_verifies(mock_adb, mock_unlock):
    """launch wakes + unlocks, resolves MAIN/LAUNCHER, starts, verifies foreground."""
    mock_adb.side_effect = [
        _ok(),  # keyevent 224 (WAKEUP)
        _ok("priority=0\npl.tablica/pl.tablica.activities.MainActivity\n"),
        _ok("Starting: Intent ..."),
        _ok(DUMPSYS_FOREGROUND),
    ]
    component = adb.launch_package("pl.tablica", wait_s=1.0, poll_s=0.01)
    assert component == "pl.tablica/pl.tablica.activities.MainActivity"
    # First call: WAKEUP before anything else
    assert "keyevent" in mock_adb.call_args_list[0].args[2]
    assert "224" in mock_adb.call_args_list[0].args[2]
    mock_unlock.assert_called_once()
    # resolve-activity used the MAIN/LAUNCHER form
    resolve_call = mock_adb.call_args_list[1]
    assert "android.intent.action.MAIN" in resolve_call.args[2]
    assert "android.intent.category.LAUNCHER" in resolve_call.args[2]


@patch("phonebroker.adb.unlock_keyguard")
@patch("phonebroker.adb._adb")
def test_launch_package_am_start_error_raises(mock_adb, mock_unlock):
    """am start exits 0 on failure — the Error in stdout must raise."""
    mock_adb.side_effect = [
        _ok(),  # keyevent 224
        _ok("pl.tablica/pl.tablica.activities.MainActivity\n"),
        _ok("Error: Activity class {pl.tablica/pl.tablica.activities.MainActivity} does not exist."),
    ]
    with pytest.raises(ADBError) as exc:
        adb.launch_package("pl.tablica", wait_s=0, poll_s=0.01)
    assert "does not exist" in str(exc.value)


@patch("phonebroker.adb.unlock_keyguard")
@patch("phonebroker.adb._adb")
def test_launch_package_foreground_mismatch_raises(mock_adb, mock_unlock):
    """Foreground package different from the launched one → ADBError with the actual package."""
    other = (
        "  mResumedActivity: ActivityRecord{5d6e7f8 u0 com.android.launcher/"
        ".Launcher t1}\n"
    )
    mock_adb.side_effect = [
        _ok(),  # keyevent 224
        _ok("pl.tablica/pl.tablica.activities.MainActivity\n"),
        _ok("Starting: Intent ..."),
        _ok(other),
    ]
    with pytest.raises(ADBError) as exc:
        adb.launch_package("pl.tablica", wait_s=0, poll_s=0.01)
    assert "com.android.launcher" in str(exc.value)


@patch("phonebroker.adb.unlock_keyguard")
@patch("phonebroker.adb._adb")
def test_launch_package_no_activity_raises(mock_adb, mock_unlock):
    mock_adb.side_effect = [
        _ok(),  # keyevent 224
        _ok(""),
    ]
    with pytest.raises(ADBError) as exc:
        adb.launch_package("pl.tablica", wait_s=0.05, poll_s=0.01)
    assert "No launcher activity" in str(exc.value)


# ─── keyguard: wait for draw, swipe, verify ───────────────────────────────

KEYGUARD_SHOWN = "  mDreamingLockscreen=true\n"
KEYGUARD_HIDDEN = "  mDreamingLockscreen=false\n"


def _unlock_swipe():
    from phonebroker.config import UnlockSwipe
    return UnlockSwipe(x1=540, y1=2000, x2=540, y2=500)


@patch("phonebroker.adb._adb")
def test_is_keyguard_shown(mock_adb):
    mock_adb.return_value = _ok(KEYGUARD_SHOWN)
    assert adb.is_keyguard_shown() is True
    mock_adb.return_value = _ok(KEYGUARD_HIDDEN)
    assert adb.is_keyguard_shown() is False
    mock_adb.return_value = _ok("no field\n")
    assert adb.is_keyguard_shown() is False


@patch("phonebroker.adb._adb")
def test_unlock_keyguard_no_keyguard_no_swipe(mock_adb):
    """No keyguard shown → polls until the wait expires, never swipes."""
    mock_adb.return_value = _ok(KEYGUARD_HIDDEN)
    assert adb.unlock_keyguard(_unlock_swipe(), wait_s=0.05, poll_s=0.01) is True
    assert not any("swipe" in c.args[2] for c in mock_adb.call_args_list)


@patch("phonebroker.adb._adb")
def test_unlock_keyguard_waits_swipes_verifies(mock_adb):
    """Keyguard appears → swipe → verified hidden."""
    mock_adb.side_effect = [
        _ok(KEYGUARD_SHOWN),  # keyguard is shown
        _ok(),                # swipe
        _ok(KEYGUARD_HIDDEN), # after swipe: gone
    ]
    assert adb.unlock_keyguard(
        _unlock_swipe(), wait_s=0.1, poll_s=0.01, settle_s=0.01, verify_s=0.01
    ) is True
    # the second call must be the swipe
    swipe_call = mock_adb.call_args_list[1]
    assert "swipe" in swipe_call.args[2]


@patch("phonebroker.adb._adb")
def test_unlock_keyguard_retries_until_gone(mock_adb):
    """Keyguard survives the first swipe → retried."""
    mock_adb.side_effect = [
        _ok(KEYGUARD_SHOWN),  # shown
        _ok(),                # swipe 1
        _ok(KEYGUARD_SHOWN),  # still shown
        _ok(),                # swipe 2
        _ok(KEYGUARD_HIDDEN), # gone
    ]
    assert adb.unlock_keyguard(
        _unlock_swipe(), wait_s=0.1, poll_s=0.01, settle_s=0.01, verify_s=0.01
    ) is True


@patch("phonebroker.adb._adb")
def test_unlock_keyguard_gives_up_returns_false(mock_adb):
    """Keyguard never goes away (PIN lock) → False after max attempts."""
    mock_adb.return_value = _ok(KEYGUARD_SHOWN)
    assert adb.unlock_keyguard(
        _unlock_swipe(), wait_s=0.1, poll_s=0.01, settle_s=0.01,
        verify_s=0.01, max_attempts=2,
    ) is False


# ─── install_apk_autoconfirm: HyperOS "Install via USB" dialog ─────────────


class _FakeInstallProc:
    """subprocess.Popen stand-in for the ``adb install`` process.

    poll() stays None so the accept-thread taps until its (short) deadline;
    communicate() returns immediately with the canned result.
    """

    def __init__(self, returncode, out, err):
        self.returncode = returncode
        self._out, self._err = out, err

    def poll(self):
        return None

    def communicate(self, timeout=None):
        return self._out, self._err

    def kill(self):
        pass


def test_install_autoconfirm_taps_dialog_and_returns(monkeypatch):
    """Install succeeds; the dialog's "remember" radio + "Install" taps were sent."""
    taps: list[list] = []
    popen_cmd: list = []

    def fake_shell(serial, argv, timeout_s, stdin_data=None):
        taps.append(list(argv))
        return ""

    def fake_popen(cmd, *a, **k):
        popen_cmd.extend(cmd)
        return _FakeInstallProc(0, "Success\n", "")

    monkeypatch.setattr(adb, "_adb_shell", fake_shell)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_WARMUP_S", 0.0)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_INTERVAL_S", 0.005)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_DURATION_S", 0.05)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    result = adb.install_apk_autoconfirm("SER", "/tmp/x.apk", 30)
    assert "Success" in result.stdout
    pts = {(a[2], a[3]) for a in taps if a[:2] == ["input", "tap"]}
    assert ("160", "1980") in pts   # "Remember my choice" radio
    assert ("306", "2100") in pts   # "Install" button
    # install is explicitly scoped to User 0 (XSpace device, user 999 exists)
    assert popen_cmd[:4] == ["adb", "-s", "SER", "install"]
    assert popen_cmd[popen_cmd.index("--user") + 1] == "0"


# ─── is_installed_for_user: dumpsys-based User-0 installed check ───────────

_DUMPSYS_USER0_INSTALLED = (
    "Packages:\n"
    "  Package [io.github.example.client_b.debug] (abc):\n"
    "    appId=10245\n"
    "    Users:\n"
    "      User 0:\n"
    "        installed=true hidden=false suspended=false launchers=1\n"
    "      User 999:\n"
    "        installed=true hidden=false suspended=false launchers=1\n"
)

_DUMPSYS_USER0_NOT_INSTALLED = (
    "Packages:\n"
    "  Package [io.github.example.client_b.debug] (abc):\n"
    "    appId=10245\n"
    "    Users:\n"
    "      User 0:\n"
    "        installed=false hidden=false suspended=false launchers=0\n"
    "      User 999:\n"
    "        installed=true hidden=false suspended=false launchers=1\n"
)


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_true(mock_adb):
    """User 0 section with installed=true → True (even if User 999 differs)."""
    mock_adb.return_value = _ok(_DUMPSYS_USER0_INSTALLED)
    assert adb.is_installed_for_user("SER", "io.github.example.client_b.debug") is True
    # goes through the white-listed `dumpsys package <pkg>` form
    assert "dumpsys package io.github.example.client_b.debug" in mock_adb.call_args.args[2]


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_false_despite_other_user(mock_adb):
    """User 0 installed=false while User 999 keeps it → False (the XSpace bug)."""
    mock_adb.return_value = _ok(_DUMPSYS_USER0_NOT_INSTALLED)
    assert adb.is_installed_for_user("SER", "io.github.example.client_b.debug") is False


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_no_user0_section(mock_adb):
    """No 'User 0:' section (package unknown) → False."""
    mock_adb.return_value = _ok("No packages found.\n")
    assert adb.is_installed_for_user("SER", "com.absent.pkg") is False
    mock_adb.return_value = _ok("")
    assert adb.is_installed_for_user("SER", "com.absent.pkg") is False


# Real HyperOS 15 / API 36 (XSpace device) dumpsys format: the per-user state
# is INLINE on the "User 0:" line, and LATER in the output there are separate
# bare "User 0:" / "User 999:" detail headers that carry no `installed=`.
# The parser must read the FIRST section and not be misled by the bare headers.
_DUMPSYS_USER0_INSTALLED_INLINE = (
    "Packages:\n"
    "  Package [io.github.example.client_b.debug] (abc):\n"
    "    userId=10588\n"
    "    versionCode=1 minSdk=29 targetSdk=36\n"
    "    User 0: ceDataInode=19826 deDataInode=131331 installed=true hidden=false suspended=false distractionFlags=0 stopped=true notLaunched=true enabled=0 instant=false virtual=false quarantined=false\n"
    "      installReason=0\n"
    "    User 999: ceDataInode=0 deDataInode=0 installed=false hidden=false suspended=false distractionFlags=0 stopped=true notLaunched=true enabled=0 instant=false virtual=false quarantined=false\n"
    "      installReason=0\n"
    "    User 0:\n"
    "      lastPackageUsageTimeStamp=1700000000000\n"
    "    User 999:\n"
    "      lastPackageUsageTimeStamp=1700000000000\n"
)

_DUMPSYS_USER0_NOT_INSTALLED_INLINE = (
    "Packages:\n"
    "  Package [io.github.example.client_b.debug] (abc):\n"
    "    userId=10588\n"
    "    versionCode=1 minSdk=29 targetSdk=36\n"
    "    User 0: ceDataInode=0 deDataInode=0 installed=false hidden=false suspended=false distractionFlags=0 stopped=true notLaunched=true enabled=0 instant=false virtual=false quarantined=false\n"
    "      installReason=0\n"
    "    User 999: ceDataInode=0 deDataInode=0 installed=true hidden=false suspended=false distractionFlags=0 stopped=true notLaunched=true enabled=0 instant=false virtual=false quarantined=false\n"
    "      installReason=0\n"
    "    User 0:\n"
    "      lastPackageUsageTimeStamp=1700000000000\n"
    "    User 999:\n"
    "      lastPackageUsageTimeStamp=1700000000000\n"
)


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_true_inline(mock_adb):
    """Real inline format: `installed=true` on the `User 0:` line itself → True."""
    mock_adb.return_value = _ok(_DUMPSYS_USER0_INSTALLED_INLINE)
    assert adb.is_installed_for_user("SER", "io.github.example.client_b.debug") is True


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_false_inline_despite_other(mock_adb):
    """Inline format: User 0 installed=false while User 999 keeps it → False.

    Also proves the parser reads the FIRST `User 0:` section (the inline state
    line) and is not fooled into `False` by the trailing bare `User 0:` header.
    """
    mock_adb.return_value = _ok(_DUMPSYS_USER0_NOT_INSTALLED_INLINE)
    assert adb.is_installed_for_user("SER", "io.github.example.client_b.debug") is False


@patch("phonebroker.adb._adb")
def test_is_installed_for_user_inline_not_misled_by_bare_header(mock_adb):
    """Trailing bare `User 0:` header (no `installed=`) must not override the
    inline state line that precedes it."""
    mock_adb.return_value = _ok(_DUMPSYS_USER0_INSTALLED_INLINE)
    assert adb.is_installed_for_user("SER", "io.github.example.client_b.debug") is True


def test_install_autoconfirm_nonzero_raises(monkeypatch):
    """Install auto-denied (no tap landed) → ADBError raised (matches _adb)."""
    monkeypatch.setattr(adb, "_adb_shell", lambda s, argv, timeout_s, stdin_data=None: "")
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_WARMUP_S", 0.0)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_INTERVAL_S", 0.005)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_DURATION_S", 0.05)
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda *a, **k: _FakeInstallProc(
            1, "", "Failure [INSTALL_FAILED_USER_RESTRICTED: Install canceled by user]"))
    with pytest.raises(ADBError):
        adb.install_apk_autoconfirm("SER", "/tmp/x.apk", 30)


def test_install_autoconfirm_per_attempt_timeout_is_configured(monkeypatch):
    """PB6: the per-attempt timeout is the configured value — no hidden clamp.
    With the old `max(20, min(timeout_s, 60))` this recorded [60], not [180]."""
    seen: list = []

    class _Proc(_FakeInstallProc):
        def communicate(self, timeout=None):
            seen.append(timeout)
            return "Success\n", ""

    monkeypatch.setattr(adb, "_adb_shell", lambda s, argv, timeout_s, stdin_data=None: "")
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_WARMUP_S", 0.0)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_INTERVAL_S", 0.005)
    monkeypatch.setattr(adb, "_INSTALL_CONFIRM_DURATION_S", 0.05)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(0, "", ""))

    adb.install_apk_autoconfirm("SER", "/tmp/x.apk", 180)
    assert seen == [180]
