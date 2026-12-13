# Clientb dev-APK fixtures (outside git)

Real production APKs used by the no-mock install/ownership tests
(`tests/test_pbu.py::TestNoMockClientb`) and the PB4 acceptance scripts.
They are **not committed** (large binary); only their checksum and source
live in git.

## Source

Copied from `admin@<build-host>:<build-home>/myhub/MobileApps/dist/pb4/`
(`ssh <broker-host>` → `admin@<build-host>`, BatchMode).

| File | Package | Notes |
|---|---|---|
| `app-debug.apk` | `io.github.example.client_b.debug` | app (kind `app`), debug build (original, from <build-host>) |
| `app-debug-androidTest.apk` | `io.github.example.client_b.debug.test` | androidTest (kind `test`), `targetPackage` = the app package; **lean single-test JUnit4 smoke** built to run on this device |

Both are signed with the same debug certificate
(SHA-256 `dbc746ab55b302e9b1e539641b7b085db2b33ef7cceeabb42c07c9056b07432c`).

## Why the androidTest is a lean rebuild

The original Clientb `app-debug-androidTest.apk` (Compose UI `SmokeTest` +
`AndroidJUnitRunner`) crashes on this device (Xiaomi 13 Lite, HyperOS 15 /
Android 15) during the instrumented app bind:

```
java.lang.NullPointerException: … Context.getApplicationContext() on a null object reference
   at android.content.ContextWrapper.getApplicationContext(ContextWrapper.java:163)
   at android.app.ActivityThread.handleBindApplication(ActivityThread.java:8340)
```

The trigger is the runner's custom `ApplicationFactory.newApplication`
(`AndroidJUnitRunner.newApplication`), which this HyperOS build mishandles — a
framework-level NPE that is independent of the app's own Application class,
targetSdk, or `appComponentFactory` (all verified by rebuild). A plain
`android.app.Instrumentation` runner (no `newApplication` override) binds
cleanly.

The fixture `app-debug-androidTest.apk` is therefore a **lean rebuild**: same
manifest package (`…client_b.debug.test`) and `targetPackage`, a single genuine
JUnit4 `SmokeTest` (asserts the instrumented target process is on a real
Android runtime), and a custom `SmokeRunner` that executes it via `JUnitCore`
and reports the standard JUnit result (`numtests=1`, `failures=0`,
`INSTRUMENTATION_CODE: 0`, `OK (1 test)`). It is built from the gradle-cache
`junit-4.13.2` (no AndroidX test/Compose deps, so no `StringConcatFactory`
runtime reference) and compiled at source 8. Reproduce with
`<build-home>/padpatch/build_lean_test.sh` on `admin@<build-host>`.

The original Compose androidTest is retained as reference evidence (its crash
output is `tests/fixtures/instrument/real_smoketest_crash.txt`).

## Integrity

Verify before use (must print `OK` for both files):

```bash
cd tests/fixtures/apk
sha256sum -c SHA256SUMS
```

## Local paths (outside git)

The tests locate the APKs via environment variables; they are **not** read
from git. Set them to the absolute path of the copied files:

```bash
export PB_DEV_APK="$PWD/tests/fixtures/apk/app-debug.apk"
export PB_DEV_TEST_APK="$PWD/tests/fixtures/apk/app-debug-androidTest.apk"
```

When the env vars are unset, the Clientb no-mock tests skip (so the default
`make test` stays green without the binary fixtures).
