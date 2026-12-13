"""Parser for `am instrument -w -r` output.

Handles all cases: all-pass, failure, crash, timeout.
Format source: AOSP InstrumentationResultPrinter and androidx.test.runner.
"""

import re
from dataclasses import dataclass, field


@dataclass
class InstrumentResult:
    """Parsed result of an am instrument run."""
    ok: bool
    tests: int = 0
    failures: int = 0
    errors: int = 0
    crashed: bool = False
    timeout: bool = False
    raw: str = ""
    # Per-test details (from verbose output if available)
    test_names: list[str] = field(default_factory=list)
    failure_messages: list[str] = field(default_factory=list)


# Patterns for am instrument -r output (Machine-readable format)
# "INSTRUMENTATION_RESULT: test=1"
_RESULT_RE = re.compile(r"^INSTRUMENTATION_RESULT:\s*(\S+)", re.MULTILINE)
# "INSTRUMENTATION_CODE: 0". The code can be negative: AndroidJUnitRunner
# finishes a successful run with Activity.RESULT_OK (-1), so allow an optional
# minus sign (a leading '-' would otherwise make the match fail and the whole
# run be misread as a crash).
_CODE_RE = re.compile(r"^INSTRUMENTATION_CODE:\s*(-?\d+)", re.MULTILINE)
# Activity.RESULT_OK == -1 (AndroidJUnitRunner success). 0 is also accepted:
# some runners / the plain JUnit4 runner report 0 on success.
_OK_EXIT_CODES = (0, -1)
# "Process <pid> exited" or "Process crashed"
_CRASH_RE = re.compile(r"Process\s+\d+\s+(?:exited|crashed)")
# "N tests" from verbose output
_TESTS_COUNT_RE = re.compile(r"^(?:OK|FAILURES):\s*(\d+)\s+test", re.MULTILINE)
# "There were X failures:" or "There were X errors:"
_FAILURES_RE = re.compile(r"There were (\d+) failure", re.MULTILINE)
_ERRORS_RE = re.compile(r"There were (\d+) error", re.MULTILINE)
# Individual test: "test_name[hardware]: <time>ms"
_TEST_LINE_RE = re.compile(r"^([a-zA-Z0-9_\.#]+(?:\[[^\]]*\])?):\s+[\d.]+ms", re.MULTILINE)
# "OK (N tests)" or "FAILURES!!"
_OK_RE = re.compile(r"^OK\s*\((\d+)\s+tests?\)", re.MULTILINE)
_FAIL_RE = re.compile(r"^FAILURES!!", re.MULTILINE)


def parse_instrument_output(raw: str) -> InstrumentResult:
    """Parse the raw output of `am instrument -w -r`.

    Handles:
    - All tests pass: "INSTRUMENTATION_RESULT: test=1 ... INSTRUMENTATION_CODE: 0"
    - Failure: "INSTRUMENTATION_RESULT: test=1 ... numtests=3 failures=1 ... INSTRUMENTATION_CODE: 1"
    - Crash: "Process <pid> crashed" or missing INSTRUMENTATION_CODE
    - Timeout: detected by caller (sets timeout=True in the result)
    """
    result = InstrumentResult(ok=False, raw=raw)

    if not raw.strip():
        result.crashed = True
        return result

    # Check for crash
    if _CRASH_RE.search(raw):
        result.crashed = True
        return result

    # Check for timeout (caller may prepend a marker)
    if "[TIMEOUT]" in raw:
        result.timeout = True
        return result

    # Parse INSTRUMENTATION_RESULT key=value pairs
    result_vals: dict[str, str] = {}
    for m in _RESULT_RE.finditer(raw):
        kv = m.group(1)
        if "=" in kv:
            k, _, v = kv.partition("=")
            result_vals[k.strip()] = v.strip()

    # Android 15/HyperOS crash form: the result carries a ``shortMsg``
    # (e.g. "Process crashed.", a stack trace) instead of numtests/failures,
    # usually with no PID — so ``_CRASH_RE`` alone misses it. A shortMsg means
    # the instrumentation did not finish normally; treat it as a crash even
    # though INSTRUMENTATION_CODE is often 0.
    if "shortMsg" in result_vals:
        result.crashed = True
        return result

    # Parse INSTRUMENTATION_CODE
    code_m = _CODE_RE.search(raw)
    if code_m is None:
        # No code means crash or incomplete output
        result.crashed = True
        return result

    exit_code = int(code_m.group(1))

    # Extract counts
    if "numtests" in result_vals:
        result.tests = int(result_vals["numtests"])
    if "failures" in result_vals:
        result.failures = int(result_vals["failures"])
    if "errors" in result_vals:
        result.errors = int(result_vals["errors"])

    # Also try "OK (N tests)" format (verbose mode)
    ok_m = _OK_RE.search(raw)
    if ok_m and result.tests == 0:
        result.tests = int(ok_m.group(1))

    # Check for failure messages
    fail_m = _FAILURES_RE.search(raw)
    if fail_m and result.failures == 0:
        result.failures = int(fail_m.group(1))
    err_m = _ERRORS_RE.search(raw)
    if err_m and result.errors == 0:
        result.errors = int(err_m.group(1))

    # Extract test names if present
    for tm in _TEST_LINE_RE.finditer(raw):
        result.test_names.append(tm.group(1))

    # Determine ok: a normal-completion exit code (0 or RESULT_OK=-1) AND no
    # failures/errors. A non-zero, non-(-1) code (e.g. 1) is a failure.
    result.ok = (
        exit_code in _OK_EXIT_CODES
        and result.failures == 0
        and result.errors == 0
    )

    return result
