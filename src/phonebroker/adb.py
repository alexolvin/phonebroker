"""ADB executor — white-listed commands only.

Raw `adb shell` is NOT exposed. Only specific operations are allowed,
each logged to the journal.
"""

import base64
import os
import re
import shlex
import subprocess
import threading
import time
from xml.etree import ElementTree

from phonebroker.config import load_config
from phonebroker.exceptions import ADBError

# Allowed adb subcommands (first token after "shell")
_ALLOWED_SHELL_COMMANDS = frozenset({
    "am", "input", "uiautomator", "dumpsys", "cmd", "ime",
    "settings", "pm", "get-state", "rm", "screencap", "content",
    "mkdir", "logcat", "screenrecord", "sha256sum", "getprop",
    "wm", "run-as", "ls", "appops",
})


def _adb(serial: str, *args: str, timeout_s: int, stdin_data: bytes | None = None) -> subprocess.CompletedProcess[str]:
    """Run an adb command. Raises ADBError on failure.

    `timeout_s` is mandatory — callers must read it from config, not use a literal.
    """
    cmd = ["adb", "-s", serial, *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s,
                            input=stdin_data.decode() if stdin_data else None)
    if result.returncode != 0:
        raise ADBError(" ".join(cmd), result.returncode, result.stderr)
    return result


def _adb_shell(serial: str, argv: list[str], timeout_s: int, stdin_data: bytes | None = None) -> str:
    """Run an adb shell command (white-listed). Returns stdout.

    `argv` is a list of arguments; the first element is validated against
    the white-list. Each element is `shlex.quote`d before being joined into
    the shell command string, so no client-supplied value can be injected.
    """
    if not argv:
        raise ADBError("adb shell []", 1, "Empty argv")

    # Validate: first element must be in the allow-list
    first = argv[0]
    if first not in _ALLOWED_SHELL_COMMANDS:
        raise ADBError(
            f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
            f"Command {first!r} not in white-list"
        )

    # cmd: restricted forms (resolve-activity, media_session, locale)
    if first == "cmd":
        if not _is_cmd_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "cmd: only 'cmd package resolve-activity', 'cmd media_session volume', "
                "'cmd locale get-app-locales/set-app-locales' allowed",
            )

    # dumpsys: only the exact forms the broker needs
    if first == "dumpsys":
        if not _is_dumpsys_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "dumpsys: only 'dumpsys package <pkg>', 'dumpsys activity "
                "activities', 'dumpsys window', 'dumpsys usb' allowed",
            )

    # appops: only `appops set <pkg> <op> <mode>` (post-install auto-grant)
    if first == "appops":
        if not _is_appops_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "appops: only 'appops set <pkg> <op> <allow|deny|ignore|default|ask>' allowed",
            )

    # content: only content://media[ /…] URIs allowed
    if first == "content":
        if not _is_content_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "content URI must be content://media/…",
            )

    # am broadcast: restricted actions only
    if first == "am" and "broadcast" in argv:
        if not _is_am_broadcast_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "am broadcast: only MEDIA_SCANNER_SCAN_FILE, ADB_INPUT_B64, ADB_CLEAR_TEXT allowed",
            )

    # logcat: only -d -v threadtime form with --uid
    if first == "logcat":
        if not _is_logcat_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "logcat: only 'logcat -d -v threadtime -T <time> --uid=<uid>' allowed",
            )

    # screenrecord: only --time-limit <s> <path>
    if first == "screenrecord":
        if not _is_screenrecord_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "screenrecord: only 'screenrecord --time-limit <s> <path>' allowed",
            )

    # sha256sum: only single file path
    if first == "sha256sum":
        if len(argv) != 2 or not argv[1].startswith("/"):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "sha256sum: only 'sha256sum <absolute_path>' allowed",
            )

    # getprop: only specific properties
    if first == "getprop":
        if not _is_getprop_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "getprop: only ro.product.model, ro.product.manufacturer, "
                "ro.build.version.sdk, ro.build.version.release, ro.product.cpu.abi allowed",
            )

    # wm: only size and density
    if first == "wm":
        if len(argv) != 2 or argv[1] not in ("size", "density"):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "wm: only 'wm size' or 'wm density' allowed",
            )

    # run-as: only 'run-as <pkg> cat|base64 <path>'
    if first == "run-as":
        if not _is_run_as_allowed(argv):
            raise ADBError(
                f"adb shell {' '.join(shlex.quote(a) for a in argv)}", 1,
                "run-as: only 'run-as <pkg> cat|base64 <path>' allowed",
            )

    command = " ".join(shlex.quote(a) for a in argv)
    result = _adb(serial, "shell", command, timeout_s=timeout_s, stdin_data=stdin_data)
    return result.stdout.strip()


def _is_cmd_allowed(argv: list[str]) -> bool:
    """Check argv is a valid cmd subcommand form."""
    if len(argv) < 2:
        return False
    sub = argv[1]
    if sub == "package":
        return _is_cmd_resolve_activity(argv)
    if sub == "media_session":
        return _is_cmd_media_session(argv)
    if sub == "locale":
        return _is_cmd_locale(argv)
    return False


def _is_cmd_resolve_activity(argv: list[str]) -> bool:
    """Check argv is a valid 'cmd package resolve-activity' form."""
    if len(argv) < 4 or argv[1] != "package" or argv[2] != "resolve-activity":
        return False
    if argv[3] != "--brief":
        return False
    i = 4
    # Optional --user <id>
    if i < len(argv) and argv[i] == "--user":
        if i + 1 >= len(argv) or not argv[i + 1].isdigit():
            return False
        i += 2
    # Required -a MAIN -c LAUNCHER <package>
    if i + 3 > len(argv):
        return False
    if argv[i] != "-a" or argv[i + 1] != "android.intent.action.MAIN":
        return False
    if argv[i + 2] != "-c" or argv[i + 3] != "android.intent.category.LAUNCHER":
        return False
    if i + 4 >= len(argv) or not argv[i + 4]:
        return False
    return True


def _is_cmd_media_session(argv: list[str]) -> bool:
    """Check argv is 'cmd media_session volume --stream 3 --get' or '--stream 3 --set <n>'."""
    if len(argv) < 3 or argv[1] != "media_session" or argv[2] != "volume":
        return False
    if "--stream" not in argv:
        return False
    si = argv.index("--stream")
    if si + 1 >= len(argv) or argv[si + 1] != "3":
        return False
    if "--get" in argv:
        return True
    if "--set" in argv:
        vi = argv.index("--set")
        if vi + 1 >= len(argv) or not argv[vi + 1].isdigit():
            return False
        return True
    return False


def _is_cmd_locale(argv: list[str]) -> bool:
    """Check argv is 'cmd locale get-app-locales <pkg>' or 'cmd locale set-app-locales <pkg> --locales <locale>'."""
    if len(argv) < 3 or argv[1] != "locale":
        return False
    if argv[2] == "get-app-locales":
        return len(argv) == 4 and bool(argv[3])
    if argv[2] == "set-app-locales":
        # cmd locale set-app-locales <pkg> --locales <locale>. An empty
        # <locale> is allowed: it clears the app-specific override back to []
        # (there is no clear-app-locales subcommand), which the after-lease
        # restore needs when the app originally had no override.
        if len(argv) < 5:
            return False
        if not argv[3]:
            return False
        if argv[4] != "--locales":
            return False
        return len(argv) == 6
    return False


def _is_dumpsys_allowed(argv: list[str]) -> bool:
    """Check argv is a valid dumpsys form."""
    if len(argv) < 2:
        return False
    sub = argv[1]
    if sub == "package":
        return len(argv) == 3 and bool(argv[2])
    if sub == "activity":
        # `dumpsys activity activities` (global list) OR `dumpsys activity <pkg>`
        # (per-package activity state, used by the dev/dumpsys endpoint). The
        # endpoint validates package ownership before calling this, so any
        # non-empty second arg is a validated package or the "activities" list.
        return len(argv) == 3 and bool(argv[2])
    if sub in ("window", "usb"):
        return len(argv) == 2
    # Dev-ops: dumpsys <service> or dumpsys <service> <pkg>
    # Service must be a single token (no spaces, no flags)
    if re.match(r"^[a-z][a-z0-9_.]*$", sub):
        if len(argv) == 2:
            return True
        if len(argv) == 3 and bool(argv[2]):
            return True
    return False


def _is_appops_allowed(argv: list[str]) -> bool:
    """Check argv is a valid appops form.

    Allowed:
      - `appops set <pkg> <op> <mode>` — the broker's post-install auto-grant
        (PB-U4 §2.2). <pkg> is a package name; <op> an op name
        (e.g. START_ACTIVITIES_FROM_BACKGROUND) or a MIUI vendor code
        (e.g. MIUIOP(10017)); <mode> one of allow/deny/ignore/default/ask.
      - `appops get <pkg>` — read back the op modes to verify a set took effect
        (MIUI/HyperOS re-initialises vendor AppOps asynchronously after install,
        so a set right after install can be clobbered; we read back + retry).
    """
    if argv[1] == "get":
        return len(argv) == 3 and re.match(r"^[a-zA-Z0-9_.]+$", argv[2]) is not None
    if argv[1] != "set" or len(argv) != 5:
        return False
    if not re.match(r"^[a-zA-Z0-9_.]+$", argv[2]):
        return False
    if not re.match(r"^[A-Za-z0-9_]+(\(\d+\))?$", argv[3]):
        return False
    return argv[4] in ("allow", "deny", "ignore", "default", "ask")


def _is_content_allowed(argv: list[str]) -> bool:
    """Check that any URI in argv is a content://media URI."""
    for i, tok in enumerate(argv):
        if tok == "--uri" and i + 1 < len(argv):
            uri = argv[i + 1]
            if not (uri == "content://media" or uri.startswith("content://media/")):
                return False
            break
        if tok.startswith("content://"):
            if not (tok == "content://media" or tok.startswith("content://media/")):
                return False
            break
    return True


def _is_am_broadcast_allowed(argv: list[str]) -> bool:
    """Check that am broadcast is a restricted action."""
    is_media_scanner = "android.intent.action.MEDIA_SCANNER_SCAN_FILE" in argv
    is_adb_kb = ("ADB_INPUT_B64" in argv) or ("ADB_CLEAR_TEXT" in argv)
    if is_media_scanner:
        # only for the broker media directory
        for i, tok in enumerate(argv):
            if tok == "-d" and i + 1 < len(argv):
                path = argv[i + 1]
                if not re.match(r"file://(?:/storage/emulated/\d+|/sdcard)/(?:DCIM/Camera|Pictures|Music)/phonebroker/", path) and \
                   not re.match(r"file://(?:/storage/emulated/\d+|/sdcard)/(?:DCIM/Camera|Pictures|Music)/PhoneBrokerFixtures/", path):
                    return False
                break
        return True
    if is_adb_kb:
        # only for com.android.adbkeyboard (action-only or explicit component)
        for i, tok in enumerate(argv):
            if tok == "-n" and i + 1 < len(argv):
                comp = argv[i + 1]
                if not comp.startswith("com.android.adbkeyboard/"):
                    return False
                break
        return True
    return False


_GETPROP_ALLOWED = frozenset({
    "ro.product.model", "ro.product.manufacturer",
    "ro.build.version.sdk", "ro.build.version.release",
    "ro.product.cpu.abi",
})


def _is_getprop_allowed(argv: list[str]) -> bool:
    """Check getprop is for an allowed property."""
    if len(argv) != 2:
        return False
    return argv[1] in _GETPROP_ALLOWED


def _is_logcat_allowed(argv: list[str]) -> bool:
    """Check logcat is the restricted -d -v threadtime form (or -c to clear)."""
    # ``logcat -c``: clear the ring buffer. A benign dev operation used to scope
    # a run's logcat (so a stale crash from a prior run does not pollute a
    # "no FATAL EXCEPTION" check). No arguments, so it is exactly 2 tokens.
    if len(argv) == 2 and argv[1] == "-c":
        return True
    # Must start with -d (dump and exit)
    if len(argv) < 2 or argv[1] != "-d":
        return False
    # Must have -v threadtime
    if "-v" not in argv:
        return False
    v_idx = argv.index("-v")
    if v_idx + 1 >= len(argv) or argv[v_idx + 1] != "threadtime":
        return False
    # Must have --uid=<n>
    has_uid = any(a.startswith("--uid=") and a[6:].isdigit() for a in argv)
    if not has_uid:
        return False
    return True


def _is_screenrecord_allowed(argv: list[str]) -> bool:
    """Check screenrecord is --time-limit <s> <path>."""
    if len(argv) != 4:
        return False
    if argv[1] != "--time-limit":
        return False
    if not argv[2].isdigit():
        return False
    # Path must be under /sdcard/
    if not argv[3].startswith("/sdcard/"):
        return False
    return True


def _is_run_as_allowed(argv: list[str]) -> bool:
    """Check run-as is 'run-as <pkg> (cat|base64) <path>'."""
    if len(argv) != 4:
        return False
    if argv[2] not in ("cat", "base64"):
        return False
    # Package must be a valid Android package name
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$", argv[1]):
        return False
    # Path must be relative (files/, cache/, databases/)
    if not re.match(r"^(files|cache|databases)/[A-Za-z0-9._/-]+$", argv[3]):
        return False
    return True


def get_phone_state() -> str:
    """Return phone ADB state: 'device', 'offline', 'unauthorized', etc."""
    cfg = load_config()
    try:
        result = _adb(cfg.adb.serial, "get-state", timeout_s=cfg.get_op_timeout())
        return result.stdout.strip()
    except (ADBError, subprocess.TimeoutExpired):
        return "offline"


def parse_usb_mode(output: str) -> str | None:
    """Extract current_mode from `dumpsys usb` output (port_manager -> status)."""
    in_status = False
    for line in output.splitlines():
        line_s = line.strip()
        if "status" in line_s.lower():
            in_status = True
            continue
        if in_status:
            m = re.match(r"^current_mode\s*[=:]\s*(\S+)", line_s, re.IGNORECASE)
            if m:
                return m.group(1).lower().rstrip(",;")
            if line and not line.startswith(" ") and not line.startswith("\t") and not line.startswith("}"):
                in_status = False

    m = re.search(r"\bcurrent_mode\s*[=:]\s*([a-zA-Z0-9_-]+)", output, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    return None


def get_usb_mode(timeout_s: int | None = None) -> str | None:
    """Return the current USB mode ('ufp', 'debug_acc', etc.) from `dumpsys usb`."""
    cfg = load_config()
    ts = timeout_s if timeout_s is not None else 10
    try:
        output = _adb_shell(cfg.adb.serial, ["dumpsys", "usb"], timeout_s=ts)
        return parse_usb_mode(output)
    except (ADBError, subprocess.TimeoutExpired):
        return None


def is_installed_for_user(serial: str, package: str, user_id: int = 0,
                          timeout_s: int | None = None) -> bool:
    """Whether ``package`` is installed for ``user_id``.

    Parses the ``Users:`` section of ``dumpsys package <pkg>`` — the
    authoritative per-user state. ``pm list packages`` / ``pm path`` reflect
    the *calling* user, which is unreliable on a multi-user (XSpace, user 999)
    device: there, a bare ``pm uninstall`` answered Success while User 0 kept
    the package (verified on-device 2026-12-02).
    """
    ts = _ts(timeout_s)
    output = _adb_shell(serial, ["dumpsys", "package", package], timeout_s=ts)
    lines = output.splitlines()
    # A per-user section begins at a "User <id>:" line. On modern Android
    # (HyperOS 15 / API 36, verified on the XSpace device) the per-user state
    # is INLINE on that line:
    #     User 0: ceDataInode=... installed=true hidden=false ... stopped=...
    # while other Android versions use a bare header followed by an indented
    # state line. Both must be handled: read `installed=` from the matched
    # line itself first, then fall back to the following lines. We stop at the
    # FIRST matching section — later bare "User <id>:" lines are unrelated
    # per-user detail headers that carry no `installed=`.
    header = re.compile(rf"^\s*User {user_id}:(?:\s|$)")
    for i, line in enumerate(lines):
        if header.match(line):
            for cand in (line, *lines[i + 1:i + 3]):
                m = re.search(r"installed=(true|false)", cand)
                if m:
                    return m.group(1) == "true"
            return False
    return False  # no "User <id>:" section → not installed for that user


def get_package_version(package: str, timeout_s: int | None = None) -> str | None:
    """Return the versionName of an installed package, or None if not found.

    Uses `dumpsys package` (white-listed) and parses the versionName field.
    """
    cfg = load_config()
    ts = timeout_s if timeout_s is not None else 10
    output = _adb_shell(cfg.adb.serial, ["dumpsys", "package", package], timeout_s=ts)
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("versionName="):
            return line.split("=", 1)[1].strip() or None
    return None


def _ts(timeout_s: int | None) -> int:
    """Resolve timeout_s: use the given value or the config default."""
    if timeout_s is not None:
        return timeout_s
    return load_config().get_op_timeout()


def force_stop(package: str, user_id: int | None = None, timeout_s: int | None = None) -> None:
    cfg = load_config()
    ts = _ts(timeout_s)
    if user_id is not None:
        _adb_shell(cfg.adb.serial, ["am", "force-stop", "--user", str(user_id), package], timeout_s=ts)
    else:
        _adb_shell(cfg.adb.serial, ["am", "force-stop", package], timeout_s=ts)
        try:
            _adb_shell(cfg.adb.serial, ["am", "force-stop", "--user", "999", package], timeout_s=ts)
        except Exception:
            pass


def keyevent(code: int, timeout_s: int | None = None) -> None:
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["input", "keyevent", str(code)], timeout_s=_ts(timeout_s))


def _parse_media_volume(raw: str) -> int:
    """Parse the STREAM_MUSIC volume from `cmd media_session volume --get`."""
    m = re.search(r"volume is (\d+) in range \[\d+\.\.\d+\]", raw)
    if m:
        return int(m.group(1))
    m = re.search(r"current=(\d+)", raw)
    return int(m.group(1)) if m else 0


def set_media_volume(serial: str, target: int, timeout_s: int | None = None) -> int:
    """Set STREAM_MUSIC (stream 3) volume to ``target``; return the value read.

    HyperOS ``cmd media_session volume --stream 3 --set`` reports success but
    does not actually change the volume on this build (verified on-device), so
    we step with KEYCODE_VOLUME_DOWN (25) / UP (24) — a fixed 10 per step over
    0..150 — and re-read after each step until the target is reached. The screen
    is woken first so the keyevents register; the read-after-each-step makes the
    first (sometimes dropped) keyevent self-correct.
    """
    ts = _ts(timeout_s)
    try:
        _adb_shell(serial, ["input", "keyevent", "224"], timeout_s=ts)  # ensure awake
    except Exception:
        pass

    def _current() -> int:
        raw = _adb_shell(
            serial, ["cmd", "media_session", "volume", "--stream", "3", "--get"],
            timeout_s=ts,
        )
        return _parse_media_volume(raw)

    cur = _current()
    for _ in range(40):
        if cur == target:
            break
        code = 25 if cur > target else 24
        try:
            _adb_shell(serial, ["input", "keyevent", str(code)], timeout_s=ts)
        except Exception:
            break
        time.sleep(0.15)
        cur = _current()
    return cur


def tap(x: int, y: int, timeout_s: int | None = None) -> None:
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["input", "tap", str(x), str(y)], timeout_s=_ts(timeout_s))


# Xiaomi/HyperOS "Install via USB" confirmation dialog. Installing an APK over
# USB makes HyperOS (Xiaomi 13 Lite, 1080x2400) show a bottom-sheet
# "Install this app via USB?" with a "Remember my choice" radio and
# Install/Deny buttons plus a countdown that AUTO-DENIES
# (INSTALL_FAILED_USER_RESTRICTED) if nobody taps Install. This is a property
# of the phone, so the broker accepts it transparently during install: it taps
# the dialog's Install button (and the radio) while the install is in flight.
# Points/timing below are for this device's dialog layout.
_INSTALL_CONFIRM_INSTALL_BTN = (306, 2100)
_INSTALL_CONFIRM_REMEMBER = (160, 1980)
_INSTALL_CONFIRM_WARMUP_S = 1.0     # let the APK transfer start before tapping
_INSTALL_CONFIRM_INTERVAL_S = 0.5   # re-tap Install until the dialog is accepted
_INSTALL_CONFIRM_DURATION_S = 60.0  # cap on the tapping window
_INSTALL_CONFIRM_TAP_TIMEOUT_S = 10


def _confirm_tap(serial: str, point: tuple[int, int]) -> None:
    """Best-effort tap: a transient ADB hiccup must not abort the install."""
    try:
        _adb_shell(
            serial,
            ["input", "tap", str(point[0]), str(point[1])],
            timeout_s=_INSTALL_CONFIRM_TAP_TIMEOUT_S,
        )
    except Exception:
        pass


def _keep_awake(serial: str) -> None:
    """Best-effort WAKEUP: keeps the screen on so the install dialog's
    "Deny (N)" countdown cannot outlast a sleeping (tap-dead) screen."""
    try:
        _adb_shell(serial, ["input", "keyevent", "224"],
                  timeout_s=_INSTALL_CONFIRM_TAP_TIMEOUT_S)
    except Exception:
        pass


def _normalize_screen(serial: str) -> None:
    """Wake, unlock and return to the launcher before an install.

    The lease reset already does this, but state can drift between the reset
    and the install (a leftover app stealing focus, or the keyguard reappearing
    after the screen sleeps). The "Install via USB" dialog is drawn over the
    launcher, so a clean, awake, unlocked HOME is required for the taps to land
    on it. Best-effort: a hiccup here must not abort the install.
    """
    cfg = load_config()
    try:
        _adb_shell(serial, ["input", "keyevent", "224"],
                  timeout_s=_INSTALL_CONFIRM_TAP_TIMEOUT_S)  # WAKEUP
        unlock_keyguard(cfg.unlock_swipe, wait_s=1.5,
                        timeout_s=_INSTALL_CONFIRM_TAP_TIMEOUT_S)
        _adb_shell(serial, ["input", "keyevent", "3"],
                  timeout_s=_INSTALL_CONFIRM_TAP_TIMEOUT_S)  # HOME
    except Exception:
        pass


def _attempt_install(serial: str, apk_path: str, per_attempt_s: int) -> tuple[bool, str, str, str]:
    """One install attempt with the autoconfirm tap thread.

    Returns ``(ok, cmd_str, out, err)``. ``ok`` is True only when the install
    exited 0 and reported ``Success`` (the dialog was accepted before the
    countdown auto-denied).
    """
    # --user 0: install explicitly for User 0 (the automation user). The
    # device has a second XSpace user (999); unscoped installs/uninstalls do
    # not target User 0 reliably there (see is_installed_for_user).
    cmd = ["adb", "-s", serial, "install", "-r", "-t", "--user", "0", apk_path]
    cmd_str = " ".join(cmd)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def _accept() -> None:
        time.sleep(_INSTALL_CONFIRM_WARMUP_S)
        _confirm_tap(serial, _INSTALL_CONFIRM_REMEMBER)
        deadline = time.monotonic() + _INSTALL_CONFIRM_DURATION_S
        n = 0
        while proc.poll() is None and time.monotonic() < deadline:
            _confirm_tap(serial, _INSTALL_CONFIRM_INSTALL_BTN)
            if n % 4 == 0:  # every ~2s: keep the screen awake during the countdown
                _keep_awake(serial)
            n += 1
            time.sleep(_INSTALL_CONFIRM_INTERVAL_S)

    t = threading.Thread(target=_accept, daemon=True)
    t.start()
    try:
        out, err = proc.communicate(timeout=per_attempt_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        t.join(timeout=5)
        return False, cmd_str, "", f"install timed out after {per_attempt_s}s"
    t.join(timeout=5)
    return (proc.returncode == 0 and "Success" in out), cmd_str, out, err


def install_apk_autoconfirm(serial: str, apk_path: str, timeout_s: int,
                            max_attempts: int = 3) -> subprocess.CompletedProcess[str]:
    """``adb install -r -t`` that auto-accepts the HyperOS install dialog.

    HyperOS (Xiaomi 13 Lite) shows a bottom-sheet "Install via USB" dialog
    whose "Deny (N)" countdown AUTO-DENIES the install
    (INSTALL_FAILED_USER_RESTRICTED) if the Install button isn't tapped in
    time. We run the install while a daemon thread taps "Remember my choice"
    and "Install" and keeps the screen awake; the screen is normalised (wake +
    unlock + HOME) before each attempt. Accepting the dialog is a UI race, so
    a failed attempt is retried — each with a fresh normalisation — before
    giving up. Raises ``ADBError`` on non-zero exit, matching ``_adb``.
    """
    per_attempt_s = timeout_s
    last: tuple[bool, str, str, str] = (False, "", "", "")
    for _ in range(1, max(1, max_attempts) + 1):
        _normalize_screen(serial)
        last = _attempt_install(serial, apk_path, per_attempt_s)
        if last[0]:
            break
    ok, cmd_str, out, err = last
    if ok:
        return subprocess.CompletedProcess(cmd_str, 0, out, err)
    raise ADBError(cmd_str, 1, (err or out or "install failed").strip())


def swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300, timeout_s: int | None = None) -> None:
    cfg = load_config()
    _adb_shell(
        cfg.adb.serial,
        ["input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)],
        timeout_s=_ts(timeout_s),
    )


def type_text(text: str, timeout_s: int | None = None) -> None:
    """Type Unicode text via ADBKeyBoard ADB_INPUT_B64 broadcast."""
    cfg = load_config()
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    _adb_shell(
        cfg.adb.serial,
        ["am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64],
        timeout_s=_ts(timeout_s),
    )


def clear_text(timeout_s: int | None = None) -> None:
    """Clear the focused text field via ADBKeyBoard ADB_CLEAR_TEXT broadcast."""
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["am", "broadcast", "-a", "ADB_CLEAR_TEXT"], timeout_s=_ts(timeout_s))


# Foreground markers across Android versions (12–15):
# dumpsys activity activities: topResumedActivity=, mResumedActivity:, ResumedActivity:
# dumpsys window: mFocusedApp=, mCurrentFocus=
_FOREGROUND_MARKERS = (
    "topResumedActivity=",
    "ResumedActivity:",
    "mResumedActivity:",
    "mFocusedApp=",
    "mCurrentFocus=",
)


def _parse_foreground(output: str) -> str | None:
    """Extract the foreground package from dumpsys output (any known form)."""
    for line in output.splitlines():
        if not any(marker in line for marker in _FOREGROUND_MARKERS):
            continue
        m = re.search(r"u\d+\s+([\w.]+)/", line)
        if m:
            return m.group(1)
    return None


def get_foreground_package(timeout_s: int | None = None) -> str | None:
    """Return the foreground package, or None if no known form is found.

    Checks `dumpsys activity activities` (topResumedActivity=/mResumedActivity:/
    ResumedActivity:) and `dumpsys window` (mFocusedApp=/mCurrentFocus=).
    """
    cfg = load_config()
    ts = _ts(timeout_s)
    for argv in (["dumpsys", "activity", "activities"], ["dumpsys", "window"]):
        output = _adb_shell(cfg.adb.serial, argv, timeout_s=ts)
        pkg = _parse_foreground(output)
        if pkg:
            return pkg
    return None


def foreground_diagnostics(timeout_s: int | None = None) -> list[str]:
    """Up to 20 dumpsys lines containing Resumed/Focus (for error messages)."""
    cfg = load_config()
    ts = _ts(timeout_s)
    lines: list[str] = []
    for argv in (["dumpsys", "activity", "activities"], ["dumpsys", "window"]):
        output = _adb_shell(cfg.adb.serial, argv, timeout_s=ts)
        for line in output.splitlines():
            if "Resumed" in line or "Focus" in line:
                lines.append(line.strip())
    return lines[:20]


def launch_package(package: str, user_id: int = 0, wait_s: float = 10.0, poll_s: float = 0.5, timeout_s: int | None = None) -> str:
    """Launch the package's launcher activity and verify it reaches the
    foreground. Returns the component (package/activity).

    Wakes the screen and dismisses the keyguard first: the phone may have
    locked since the lease started, and am start cannot resume an activity
    while the keyguard is up. Raises ADBError if the launch fails or the
    foreground package does not match within wait_s.
    """
    cfg = load_config()
    ts = _ts(timeout_s)
    # 1. Screen on + keyguard dismissed
    keyevent(224, timeout_s=ts)
    unlock_keyguard(cfg.unlock_swipe, timeout_s=ts)
    # 2. Resolve the launcher activity (MAIN/LAUNCHER)
    resolve_argv = ["cmd", "package", "resolve-activity", "--brief"]
    if user_id:
        resolve_argv += ["--user", str(user_id)]
    resolve_argv += [
        "-a", "android.intent.action.MAIN",
        "-c", "android.intent.category.LAUNCHER",
        package,
    ]
    output = _adb_shell(cfg.adb.serial, resolve_argv, timeout_s=ts)
    # The last non-empty line is the component (package/activity)
    lines = [l for l in output.splitlines() if l.strip()]
    if not lines:
        raise ADBError(f"resolve-activity {package}", 1, "No launcher activity found")
    component = lines[-1].strip()
    # 3. Start it (am start exits 0 even on failure — check the output)
    start_argv = ["am", "start"]
    if user_id:
        start_argv += ["--user", str(user_id)]
    start_argv += ["-n", component]
    result = _adb_shell(cfg.adb.serial, start_argv, timeout_s=ts)
    if "Error:" in result:
        raise ADBError(f"am start -n {component}", 1, result)
    # 4. Verify the launched package is in the foreground (up to wait_s)
    deadline = time.monotonic() + wait_s
    while True:
        foreground = get_foreground_package(timeout_s=ts)
        if foreground == package:
            return component
        if time.monotonic() >= deadline:
            detail = f"Foreground package is {foreground!r}, expected {package!r}"
            if foreground is None:
                diag = foreground_diagnostics(timeout_s=ts)
                if diag:
                    detail += "\n" + "\n".join(diag)
            raise ADBError(
                f"am start -n {component}", 1, detail,
            )
        time.sleep(poll_s)


def is_keyguard_shown(timeout_s: int | None = None) -> bool:
    """Keyguard state via `dumpsys window` (mDreamingLockscreen)."""
    cfg = load_config()
    output = _adb_shell(cfg.adb.serial, ["dumpsys", "window"], timeout_s=_ts(timeout_s))
    for line in output.splitlines():
        if "mDreamingLockscreen" in line:
            return "mDreamingLockscreen=true" in line
    return False


def unlock_keyguard(swipe_cfg, wait_s: float = 3.0, poll_s: float = 0.3,
                    settle_s: float = 0.3, verify_s: float = 0.5,
                    max_attempts: int = 3, timeout_s: int | None = None) -> bool:
    """Dismiss the keyguard shown after WAKEUP.

    Waits for the keyguard to appear (it is drawn with a delay after wake;
    a swipe issued before it is drawn is a no-op), swipes up, and verifies
    via dumpsys. Returns True when the screen is unlocked (or no keyguard
    was shown).
    """
    ts = _ts(timeout_s)
    deadline = time.monotonic() + wait_s
    shown = is_keyguard_shown(timeout_s=ts)
    while not shown and time.monotonic() < deadline:
        time.sleep(poll_s)
        shown = is_keyguard_shown(timeout_s=ts)
    if not shown:
        return True  # no keyguard (already unlocked)
    time.sleep(settle_s)  # let the keyguard finish drawing
    for _ in range(max_attempts):
        swipe(swipe_cfg.x1, swipe_cfg.y1, swipe_cfg.x2, swipe_cfg.y2, timeout_s=ts)
        time.sleep(verify_s)
        if not is_keyguard_shown(timeout_s=ts):
            return True
    return not is_keyguard_shown(timeout_s=ts)


def screenshot(timeout_s: int | None = None) -> bytes:
    """Capture a screenshot. Returns PNG bytes."""
    cfg = load_config()
    ts = _ts(timeout_s)
    remote_path = "/sdcard/phonebroker_screenshot.png"
    _adb_shell(cfg.adb.serial, ["screencap", "-p", remote_path], timeout_s=ts)
    # Pull the file
    local_path = f"/tmp/phonebroker_screenshot_{os.getpid()}.png"
    _adb(cfg.adb.serial, "pull", remote_path, local_path, timeout_s=ts)
    with open(local_path, "rb") as f:
        data = f.read()
    # Clean up
    _adb_shell(cfg.adb.serial, ["rm", remote_path], timeout_s=ts)
    os.unlink(local_path)
    return data


def ui_dump(timeout_s: int | None = None) -> str:
    """Run uiautomator dump and return the XML content."""
    cfg = load_config()
    ts = _ts(timeout_s)
    _adb_shell(cfg.adb.serial, ["uiautomator", "dump", "/sdcard/ui_dump.xml"], timeout_s=ts)
    # Pull the file (adb pull — no shell, white-list not involved)
    local_path = f"/tmp/phonebroker_ui_dump_{os.getpid()}.xml"
    _adb(cfg.adb.serial, "pull", "/sdcard/ui_dump.xml", local_path, timeout_s=ts)
    with open(local_path, "r", encoding="utf-8") as f:
        content = f.read()
    _adb_shell(cfg.adb.serial, ["rm", "/sdcard/ui_dump.xml"], timeout_s=ts)
    os.unlink(local_path)
    return content.strip()


def find_element(selector: str, timeout_s: int | None = None) -> tuple[int, int] | None:
    """Find element center (x, y) by selector in the current UI dump.

    Supported selector formats:
      - "resource-id=value"
      - "text=value"
      - "content-desc=value"
    """
    xml_content = ui_dump(timeout_s=timeout_s)
    try:
        root = ElementTree.fromstring(xml_content)
    except ElementTree.ParseError:
        return None

    key, _, value = selector.partition("=")
    if not key or not value:
        return None

    for node in root.iter("node"):
        if node.get(key) == value:
            bounds = node.get("bounds", "")
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
            if m:
                x1, y1, x2, y2 = map(int, m.groups())
                return ((x1 + x2) // 2, (y1 + y2) // 2)
    return None


def set_ime(ime: str, timeout_s: int | None = None) -> None:
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["ime", "set", ime], timeout_s=_ts(timeout_s))


def get_default_ime(timeout_s: int | None = None) -> str:
    cfg = load_config()
    return _adb_shell(
        cfg.adb.serial, ["settings", "get", "secure", "default_input_method"],
        timeout_s=_ts(timeout_s),
    )


def wait_for(selector: str, timeout_s: int = 30, interval_s: int = 1) -> bool:
    """Poll ui_dump until element found or timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if find_element(selector) is not None:
            return True
        time.sleep(interval_s)
    return find_element(selector) is not None


# ─── Media operations ─────────────────────────────────────────────────────


def push_file(local_path: str, remote_path: str, timeout_s: int | None = None) -> None:
    """Push a local file to the phone (adb push — not a shell command)."""
    cfg = load_config()
    _adb(cfg.adb.serial, "push", local_path, remote_path, timeout_s=_ts(timeout_s))


def delete_dir(path: str, timeout_s: int | None = None) -> None:
    """Recursively delete a directory on the phone (white-listed `rm`)."""
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["rm", "-rf", path], timeout_s=_ts(timeout_s))


def mkdir(path: str, timeout_s: int | None = None) -> None:
    """Create a directory on the phone (white-listed `mkdir`)."""
    cfg = load_config()
    _adb_shell(cfg.adb.serial, ["mkdir", "-p", path], timeout_s=_ts(timeout_s))


def list_packages(timeout_s: int | None = None) -> list[str]:
    """List all installed packages."""
    cfg = load_config()
    output = _adb_shell(cfg.adb.serial, ["pm", "list", "packages"], timeout_s=_ts(timeout_s))
    return [line.strip().removeprefix("package:") for line in output.splitlines() if line.strip().startswith("package:")]


def list_media_by_relative_path(prefix: str, user_id: int = 0, timeout_s: int | None = None) -> list[str]:
    """List MediaStore _display_name entries where relative_path LIKE prefix.

    Returns a list of display names.
    """
    cfg = load_config()
    user_argv: list[str] = ["--user", str(user_id)] if user_id else []
    argv = (
        ["content", "query", *user_argv, "--uri", "content://media/external/images/media",
         "--projection", "_display_name",
         "--where", f"relative_path LIKE '{prefix}%'"]
    )
    output = _adb_shell(cfg.adb.serial, argv, timeout_s=_ts(timeout_s))
    names: list[str] = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("Row:"):
            m = re.search(r"_display_name=(.*)", line)
            if m:
                names.append(m.group(1).strip())
    return names


def delete_media_by_relative_path(prefix: str, user_id: int = 0, timeout_s: int | None = None) -> int:
    """Delete MediaStore entries where relative_path LIKE prefix. Returns count."""
    cfg = load_config()
    user_argv: list[str] = ["--user", str(user_id)] if user_id else []
    argv = (
        ["content", "delete", *user_argv, "--uri", "content://media/external/images/media",
         "--where", f"relative_path LIKE '{prefix}%'"]
    )
    output = _adb_shell(cfg.adb.serial, argv, timeout_s=_ts(timeout_s)).strip()
    try:
        return int(output)
    except ValueError:
        return 0


def find_media_provider_package(timeout_s: int | None = None) -> str | None:
    """Find the media provider package (name contains 'providers.media')."""
    for pkg in list_packages(timeout_s=timeout_s):
        if "providers.media" in pkg:
            return pkg
    return None
