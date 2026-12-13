"""Check that non-shell adb subcommands are only used in allowed functions.

Non-shell subcommands (install, uninstall, exec-out, logcat, push, pull)
bypass the _adb_shell white-list. They are allowed only in the functions
listed in ALLOWED_SUBCOMMANDS below.

Self-test (probe in a temporary clone): the check is run against a temp
copy of src/phonebroker/adb.py with an injected violation; the gate fails
hard if the violation is not detected or the pristine file is flagged.
"""

import ast
import sys
import tempfile
from pathlib import Path

# Non-shell subcommands and the functions allowed to use them.
# Add new entries here as PB2 introduces install/uninstall/exec-out/logcat.
ALLOWED_SUBCOMMANDS: dict[str, list[str]] = {
    "install": [],
    "uninstall": [],
    "exec-out": [],
    "logcat": [],
    "push": ["push_file"],
    "pull": ["screenshot", "ui_dump"],
}


def find_violations(source: str) -> list[tuple[int, str]]:
    """Return [(line, snippet)] of _adb(..., subcommand, ...) calls
    where subcommand is a non-shell command used in a function not in
    the allow-list for that subcommand."""
    tree = ast.parse(source)

    # Map: function name -> set of line numbers in that function
    func_lines: dict[str, set[int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines: set[int] = set()
            for sub in ast.walk(node):
                if hasattr(sub, "lineno"):
                    lines.add(sub.lineno)
            func_lines[node.name] = lines

    # Determine which function each _adb call belongs to
    def _enclosing_func(lineno: int) -> str | None:
        for name, lines in func_lines.items():
            if lineno in lines:
                return name
        return None

    violations = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_adb"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
        ):
            continue
        subcommand = node.args[1].value
        if subcommand not in ALLOWED_SUBCOMMANDS:
            continue
        func = _enclosing_func(node.lineno)
        allowed_fns = ALLOWED_SUBCOMMANDS[subcommand]
        if func is None or func not in allowed_fns:
            violations.append(
                (node.lineno, source.splitlines()[node.lineno - 1].strip())
            )
    return violations


def self_test(adb_path: Path) -> bool:
    """Probe in a temporary clone of adb.py.

    1. Pristine copy must not be flagged.
    2. A clone with an injected _adb(..., "pull", ...) call in a function
       not in the allow-list must be detected.
    """
    src = adb_path.read_text(encoding="utf-8")
    if find_violations(src):
        print("FAIL: self-test — pristine adb.py flagged", file=sys.stderr)
        return False

    # Inject a violation: a _adb(..., "pull", ...) call in a function
    # that is NOT in the allow-list for "pull"
    anchor = "def get_phone_state"
    injected = src.replace(
        anchor,
        'def _probe_pull_bypass(serial):\n'
        '    return _adb(serial, "pull", "/sdcard/x.png", "/tmp/x.png", timeout_s=30)\n'
        "\n\n\n" + anchor,
        1,
    )
    if injected == src:
        print("FAIL: self-test — could not inject probe (anchor missing)",
              file=sys.stderr)
        return False

    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "adb.py"
        clone.write_text(injected, encoding="utf-8")
        if not find_violations(clone.read_text(encoding="utf-8")):
            print("FAIL: self-test — injected violation not detected",
                  file=sys.stderr)
            return False
    return True


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    adb_path = repo_root / "src" / "phonebroker" / "adb.py"

    if not self_test(adb_path):
        return 1

    all_violations: list[tuple[str, int, str]] = []
    for path in sorted((repo_root / "src" / "phonebroker").glob("*.py")):
        for lineno, line in find_violations(path.read_text(encoding="utf-8")):
            all_violations.append(
                (str(path.relative_to(repo_root)), lineno, line)
            )

    if all_violations:
        print("FAIL: non-shell adb subcommand outside allowed function:")
        for rel, lineno, line in all_violations:
            print(f"  {rel}:{lineno}: {line}")
        print("\n  Allowed subcommands per function:")
        for sub, fns in ALLOWED_SUBCOMMANDS.items():
            print(f"    {sub}: {fns}")
        return 1

    print("ADB subcommand check passed: all non-shell subcommands in allowed functions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
