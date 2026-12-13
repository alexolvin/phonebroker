# PhoneBroker

**Languages:** English | [Русский](README.ru.md)

<p align="left">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue.svg">
</p>

Single-phone ADB broker service. Mediates exclusive access to one Android phone
for client projects via a lease/queue API with per-project tokens, per-platform
rate limits, and a whitelisted set of ADB operations.

## Features

- **Exclusive leases** — one active lease at a time; other requests queue with
  priority (`interactive` | `background`) and a starvation guard.
- **Per-project Bearer tokens** — each client project gets its own token
  (`PHONEBROKER_TOKEN_*`); the owner token is rejected on project endpoints.
- **Per-platform limits** — minimum interval between leases and a daily cap,
  configurable per platform and per priority.
- **Whitelisted ADB operations only** — no raw `adb shell` through the API:
  launch, tap, tap_selector, swipe, text, keyevent, screenshot, ui_dump, wait_for.
- **Maintenance mode** — the owner can pause all client traffic
  (`/maintenance/*`) and drive the phone directly.
- **Hardened host integration** — dedicated `phonebroker` system user,
  nftables rules that restrict ADB ports to that user, a forced-command SSH
  daemon on port 2222 for owner access, systemd units, udev rule.
- **Platform package sync** — `make platforms` matches installed phone
  packages to configured platforms by keyword and keeps the binding up to date.

## Requirements

- Linux host (Debian/Ubuntu tested) with `systemd`, `nftables`, `openssh-server`
- Python 3.12+
- ADB (`adb` on PATH) and one Android phone connected via USB with ADB enabled
- `sudo` for installation
- Optional: Tailscale on the host — the installer pins the private sshd to the
  Tailscale IP when available; otherwise it listens on `0.0.0.0`
- Optional (owner convenience): a Windows laptop with PowerShell 5.1+,
  `scrcpy`, and `adb` for screen access

### Device prerequisites

The phone's keyguard (screen lock) must be **enabled** for the lease
unlock flow (`unlock_swipe`) to work. Verify with:

```bash
adb shell locksettings get-disabled
# Expected: false
```

If it returns `true`, enable keyguard without a PIN:

```bash
adb shell locksettings set-disabled false
```

The broker performs a swipe gesture (`unlock_swipe`) at lease start to
dismiss the keyguard. If keyguard is disabled, the swipe is a no-op and
the acceptance test T17 (unlock at lease start) will fail.

## Quick start

```bash
git clone https://github.com/alexolvin/phonebroker.git
cd phonebroker

# 1. Create config/broker.local.yaml (gitignored) with the phone's ADB serial
#    (see `adb devices`):
#      adb:
#        serial: "YOUR_ADB_SERIAL"

# 2. Install (system user, udev, nftables, systemd, ADB key, tokens, ADBKeyBoard):
sudo make install
# Log: /tmp/phonebroker-install.log

# 3. On the laptop (PowerShell) — SSH config + phone.ps1 + verification:
#    the installer prints the exact scp + powershell commands

# 4. Install the platform apps on the phone, then bind packages:
sudo make platforms
# Log: /tmp/phonebroker-platforms.log

# 5. Run acceptance tests T1–T12:
sudo make acceptance
# Log: /tmp/phonebroker-acceptance.log
```

The service listens on `127.0.0.1:8090`.

## Configuration

The repository ships `config/broker.yaml` with public defaults. Local values
that must not be published (real ADB serial, client projects, owner SSH key
comment) live in **`config/broker.local.yaml`**, which is gitignored.
`make install` merges the two into `/etc/phonebroker/broker.yaml`, the single
runtime source:

```yaml
# config/broker.local.yaml (gitignored — example)
adb:
  serial: "YOUR_ADB_SERIAL"
ssh:
  key_comment: "your-key-comment"   # comment of the owner key in authorized_keys
clients:
  client_a:
    env_file: "/path/to/client/project/.env"
```

| Key | Purpose | Default |
|---|---|---|
| `port` | API port | `8090` |
| `adb.serial` | ADB serial of the phone — **set in `config/broker.local.yaml`** | `YOUR_ADB_SERIAL` |
| `heartbeat_timeout_s` | Lease is requeued when the client stops heartbeating | `60` |
| `check_interval_s` | Queue re-check interval | `2` |
| `starvation_threshold` | Queued lease is promoted after N checks | `5` |
| `platforms.<id>.package` | Package name bound to the platform | `""` |
| `platforms.<id>.keywords` | Keywords for automatic package matching | `[]` |
| `platforms.<id>.max_duration_s` | Per-platform max lease duration overrides (seconds) | `{}` |
| `defaults.background` / `defaults.interactive` | Max lease duration (seconds) per priority | see file |
| `clients.<name>` | One entry per client project (local config); a token is generated for each | `{}` |
| `data_dir` | SQLite + screenshots | `/var/lib/phonebroker` |

**Tokens.** `make install` generates `PHONEBROKER_TOKEN_OWNER` and one
`PHONEBROKER_TOKEN_<NAME>` per client into `/etc/phonebroker/env`
(root:phonebroker, 640). Rotate a single token with:

```bash
sudo make token PROJECT=client_a
```

### Rate limiting

The broker does not limit the frequency of actions on marketplace platforms —
that is the client's responsibility. The broker enforces only:
exclusive phone access (one active lease), priority queue with starvation
protection, per-priority `max_duration_s` (lease cap), and heartbeat timeout.

## Usage

All project endpoints require `Authorization: Bearer <token>`.

```bash
# Acquire a lease (HTTP 201; body status is "active" or "waiting")
curl -X POST http://127.0.0.1:8090/lease \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"platform":"vinted","operation":"listing","priority":"background","max_duration_s":600}'

# Keep the lease alive
curl -X POST http://127.0.0.1:8090/lease/<id>/heartbeat -H "Authorization: Bearer $TOKEN"

# Run a whitelisted operation
curl -X POST http://127.0.0.1:8090/lease/<id>/ops/launch -H "Authorization: Bearer $TOKEN"

# Complete the lease
curl -X DELETE http://127.0.0.1:8090/lease/<id> -H "Authorization: Bearer $TOKEN"
```

**Endpoints (21):**

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Service + phone state (incl. `version_name` per platform) |
| POST | `/lease` | Request a lease (201; `status` is `active` or `waiting`) |
| GET | `/lease/{id}` | Lease status |
| DELETE | `/lease/{id}` | Complete an active lease |
| POST | `/lease/{id}/heartbeat` | Heartbeat |
| GET | `/leases` | Project's leases |
| GET | `/lease/{id}/history` | Operation journal |
| POST | `/maintenance/start` | Enter maintenance (owner) |
| POST | `/maintenance/renew` | Renew maintenance (owner) |
| POST | `/maintenance/end` | End maintenance (owner) |
| POST | `/lease/{id}/ops/launch` | Launch: marketplace → the platform package; dev lease → the body `package` (must be owned) |
| POST | `/lease/{id}/ops/tap` | Tap at `x`,`y` |
| POST | `/lease/{id}/ops/tap_selector` | Tap a UI selector |
| POST | `/lease/{id}/ops/swipe` | Swipe `x1,y1 → x2,y2` |
| POST | `/lease/{id}/ops/text` | Type text (Unicode) |
| POST | `/lease/{id}/ops/keyevent` | Send a key event |
| POST | `/lease/{id}/ops/screenshot` | Screenshot (base64) |
| POST | `/lease/{id}/ops/ui_dump` | UI hierarchy dump |
| POST | `/lease/{id}/ops/wait_for` | Wait for a selector |
| POST | `/lease/{id}/ops/push_media` | Push images to phone (multipart, ≤20 × 15 MB) |
| GET | `/diagnostics/media` | List MediaStore entries under phonebroker dir (owner) |
| GET | `/diagnostics/device?cmd=activity\|window\|package&pkg=<pkg>` | Raw dumpsys output, read-only, no lease (owner/diag) |

**Management:**

```bash
sudo make token PROJECT=client_a   # rotate a token
sudo make platform ID=olx_pl PACKAGE=pl.tablica   # bind a package
sudo make platform ID=olx_pl PACKAGE=-            # unbind
sudo make uninstall                # full rollback
```

## Dev mode

Universal dev mode: any allowed client can install and test **any** APK
without broker config changes. Protection is by **package ownership** —
the broker records which client installed which package; all package
operations are restricted to that client's packages.

### Configuration

```yaml
# config/broker.yaml (public defaults)
dev:
  lease_platform: device
  allowed_clients: []          # filled in broker.local.yaml
  max_lease_s: 3600
  # ... (op_timeouts_s, dumpsys_allow, etc.)
```

```yaml
# config/broker.local.yaml (gitignored)
dev:
  allowed_clients: [client_b]
```

No per-platform `dev` blocks. No cert pins. No `test_package`. The
`device` pseudo-platform is the single entry point for all dev clients.

### Package ownership rules

| Operation | Rule |
|---|---|
| `install` | Any APK. Package, version, cert from APK. Already installed + owned by another → `409`. Kind auto-detected from `<instrumentation>` |
| `uninstall`, `clear_data`, `force_stop`, `start_timing`, `pull_app_file`, `app_locale`, `logcat`, `dumpsys pkg/…` | `package` param required. Must be owned by client → else `403`. After `uninstall`, ownership removed |
| `instrument` | `test_package` + its `target_package` must be owned |
| `device_info`, `dumpsys power/window/…`, `push_fixture`, `clear_fixtures`, `screen_timeout`, `media_volume`, `screenrecord` | No package; available in any dev lease |
| Lease end | Force-stop client's packages + restore settings |

### Operations

| Method | Path | Purpose |
|---|---|---|
| POST | `/lease/{id}/dev/device_info` | Device model, SDK, screen size |
| POST | `/lease/{id}/dev/install` | Install APK (multipart `apk`) |
| POST | `/lease/{id}/dev/uninstall` | `{"package": "…"}` |
| POST | `/lease/{id}/dev/clear_data` | `{"package": "…"}` → `pm clear` |
| POST | `/lease/{id}/dev/force_stop` | `{"package": "…"}` |
| POST | `/lease/{id}/dev/instrument` | `{"test_package": "…", "class_path"?}` |
| POST | `/lease/{id}/dev/logcat` | `{"package": "…", "since_utc"?}` |
| POST | `/lease/{id}/dev/dumpsys` | `{"service": "…", "package"?}` |
| POST | `/lease/{id}/dev/pull_app_file` | `{"package": "…", "path": "files/…"}` |
| POST | `/lease/{id}/dev/push_fixture` | multipart `file`, `kind`, `name` |
| POST | `/lease/{id}/dev/clear_fixtures` | Remove fixtures + MediaStore |
| POST | `/lease/{id}/dev/screen_timeout` | `{"ms": …}` — also saves + disables `stay_on_while_plugged_in` for the lease (restored at lease end), so the screen actually times out while the phone is plugged in |
| POST | `/lease/{id}/dev/media_volume` | `{"index": …}` |
| POST | `/lease/{id}/dev/app_locale` | `{"package": "…", "locale": "…"}` |
| POST | `/lease/{id}/dev/screenrecord` | `{"seconds": …}` → MP4 |
| POST | `/lease/{id}/dev/start_timing` | `{"package": "…"}` → cold-start ms |
| GET | `/lease/{id}/dev/artifacts` | List artifacts |
| GET | `/lease/{id}/dev/artifacts/{name}` | Download artifact |

### MIUI / HyperOS: background-start AppOps (`post_install_appops`)

On Xiaomi / HyperOS devices, instrumented UI tests that show a floating window
in the background are blocked until two AppOp groups are granted for the app:
"Display pop-up windows in the background" and "Autostart". Toggling them flips
three AppOps that are **lost on every reinstall** (a fresh install comes back
`ignore`/`default`) and which the OS re-initialises *asynchronously* just after
an install (an immediate set is clobbered back).

So after every successful `kind=app` install the broker automatically sets the
ops in `dev.post_install_appops` to `allow` — after a short settle, with a
read-back verify and retry — and reports the result in the install response's
`post_install` field and in the op journal:

```json
"post_install": {
  "ok": true,
  "ops": [ {"op": "10008", "ok": true, "error": ""}, … ]
}
```

Default op list for the reference Xiaomi device (`10008` = display pop-ups in
the background, `10021` = autostart):

```yaml
dev:
  post_install_appops:
    - "10008"
    - "10021"
    - "ACCESS_RESTRICTED_SETTINGS"
```

See `docs/miui_background_start.md` for the full experiment (the AppOp diff,
the deny/allow causality, and how to set/clear them). The list lives in config,
so it is tunable per device — set it to `[]` on non-Xiaomi devices to skip the
post-install step entirely.

### `pull_app_file`: app package vs `.test` package

`pull_app_file` reads a file from the app's private data dir via `run-as`,
which only works on a **debuggable** build:

- **App package** (your `…debug` build, debuggable) → works (`200`, returns the
  file). A non-existent path returns `500`.
- **`.test` package** (the androidTest APK is a release build, not debuggable)
  → `403` with a clear detail ("not debuggable"). This is expected — the test
  APK is not the app; pull from the app package instead.

### Example: curl session

```bash
# Acquire a dev lease (platform is always "device")
LEASE=$(curl -s -X POST http://127.0.0.1:8090/lease \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"platform":"device","operation":"install","priority":"interactive","max_duration_s":3600}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

# Install your APK (kind auto-detected from manifest)
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/install" \
  -H "Authorization: Bearer $TOKEN" -F apk=@app-debug.apk

# Launch your app. There is a single launch endpoint (ops/launch): for a dev
# lease pass the `package` you installed — it is owned by you, so it can be
# launched from any of your dev leases (ownership is per client, not per lease).
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/ops/launch" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"package":"com.example.myapp.debug"}'

# Run instrumentation tests
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/instrument" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"test_package":"com.example.myapp.debug.test"}'

# Clear app data
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/clear_data" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"package":"com.example.myapp.debug"}'

# Complete the lease
curl -X DELETE "http://127.0.0.1:8090/lease/$LEASE" -H "Authorization: Bearer $TOKEN"
```

### Long tap (press-and-hold)

Use `ops/swipe` with start and end at the same coordinates and a `duration_ms`:

```bash
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/ops/swipe" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"x1":540,"y1":1200,"x2":540,"y2":1200,"duration_ms":800}'
```

## Remote access

If `remote.tailscale_serve_https_port` is set (in `config/broker.local.yaml`
or `config/broker.yaml`), `make install` publishes the broker API over
Tailscale HTTPS:

```yaml
# config/broker.local.yaml
remote:
  tailscale_serve_https_port: 8444
```

The installer runs:

```bash
tailscale serve --bg --https=8444 http://127.0.0.1:8090
```

After installation, the API is reachable from any Tailscale machine:

```bash
curl https://<hostname>.<tailnet>.ts.net:8444/health
```

`make uninstall` removes the publication (`tailscale serve --https=8444 off`).
The port must not already be occupied by another `tailscale serve` entry;
otherwise the installer fails with the current `serve status` output.

## Operations

### Owner access («Телефон» shortcut)

The owner works with the phone directly through maintenance mode, from the
Windows laptop:

1. **One-time setup.** `make install` prints an scp command that copies
   `tools/windows/update-phone.ps1` to `C:\Tools\phone\` on the laptop.
   Then run it once in PowerShell:
   ```powershell
   .\update-phone.ps1 -Serial <adb-serial>
   ```
   It updates the SSH config (`Host phone`: `User phonebroker`, `Port 2222`),
   regenerates `C:\Tools\phone\phone.ps1`, and runs T11 verification.
   Create a desktop shortcut (e.g. «Телефон») that runs
   `C:\Tools\phone\phone.ps1`.
2. **Daily use.** Double-click the shortcut: an SSH session (forced command)
   starts maintenance mode and an ADB tunnel (5038 → 5037), and scrcpy opens
   the phone screen. Closing the scrcpy window ends maintenance — the phone
   is reset and platform packages are re-synced (a sync summary window is
   shown if anything changed).

### Adding a platform

- **Automatic.** Every time maintenance ends, the installed phone packages
  are matched to configured platforms by keyword and the bindings are updated.
- **Manual.**
  ```bash
  sudo make platforms                             # scan + bind all
  sudo make platform ID=olx_pl PACKAGE=pl.tablica # bind one
  sudo make platform ID=olx_pl PACKAGE=-          # unbind
  ```

### Adding a client project

1. Add an entry to `config/broker.local.yaml`:
   ```yaml
   clients:
     client_b:
       env_file: "/path/to/client_b/.env"
   ```
2. Re-run `sudo make install` (the local config is re-merged into
   `/etc/phonebroker/broker.yaml`).
3. Generate the token:
   ```bash
   sudo make token PROJECT=client_b
   ```
   `PHONEBROKER_TOKEN_CLIENT_B` is written to `/etc/phonebroker/env` and to
   the client's `.env`; the service is restarted.

### Updating

```bash
sudo make install   # idempotent — re-merges config, updates units and scripts
```

On the laptop, re-run `update-phone.ps1 -Serial <adb-serial>` to refresh the
SSH config and `phone.ps1`.

### Rollback

```bash
sudo make uninstall
```

Stops and removes the systemd units and the nftables table, restores udev
(`GROUP=plugdev`) and user-level ADB, returns the original SSH key, and
removes `/etc/phonebroker`, `/opt/phonebroker`, `/var/lib/phonebroker`, and
the `phonebroker` user. Log: `/tmp/phonebroker-uninstall.log`.

## Project structure

```text
config/           broker.yaml defaults, sshd_config, token ref map
scripts/          install/uninstall, platform binding, checks, pre-commit hook
src/phonebroker/  FastAPI app: api/, lease, queue, adb, maintenance, packages
systemd/          phonebroker, phonebroker-adb, phonebroker-sshd, phonebroker-nft
tests/            unit tests + acceptance suite T1–T12
tools/windows/    owner laptop setup (PowerShell)
```

## Testing

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

make test        # unit tests
make gates       # hardcode / secrets / powershell / adb-usage checks + shellcheck
make acceptance  # T1–T12 against the installed system (requires the phone)
```

## Security

No secrets are stored in the repository; tokens live in
`/etc/phonebroker/env` (root:phonebroker, 640) and are resolved at runtime.
The real ADB serial, client projects, and owner key reference live in the
gitignored `config/broker.local.yaml`.
ADB ports (5037, 27183) are restricted by nftables to the `phonebroker` user.
Report vulnerabilities via [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
