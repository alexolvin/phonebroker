# PB2-1: Synthetic instrument fixtures

These fixtures represent the raw output of `am instrument -w -r` for various
scenarios. Source references:

- **all-pass**: Standard output when all tests succeed. Format: `INSTRUMENTATION_RESULT:`
  line with key=value pairs, followed by `INSTRUMENTATION_CODE: 0`.
  Source: AOSP `InstrumentationResultPrinter.printResult()` → sends
  `RESULT_CODE` bundle with `numtests`, `failures`, `errors` keys.

- **failure**: At least one test failed. `INSTRUMENTATION_CODE: 1` and
  `failures=1` in the result bundle.
  Source: `androidx.test.runner.AndroidJUnitRunner` reports failures via
  `InstrumentationResultPrinter`.

- **crash**: The test process crashed. Output contains "Process <pid> crashed"
  and no `INSTRUMENTATION_CODE` line.
  Source: AOSP `InstrumentationResultPrinter` — when the process dies,
  the binder call returns with `RESULT_CODE=0` (which is ambiguous) or
  the process exits with a signal.

- **timeout**: The operation exceeded the configured timeout. The broker
  prepends `[TIMEOUT]` to the output when `subprocess.TimeoutExpired` is caught.
  This is a broker convention, not a device output.

## Expected parser results

| Fixture | ok | tests | failures | errors | crashed | timeout |
|---------|----|-------|----------|--------|---------|---------|
| all-pass | True | 3 | 0 | 0 | False | False |
| failure | False | 3 | 1 | 0 | False | False |
| crash | False | 0 | 0 | 0 | True | False |
| timeout | False | 0 | 0 | 0 | False | True |
