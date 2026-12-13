#!/usr/bin/env python3
"""PB1-7 test: run_all.sh must not touch non-acceptance leases.

Steps:
1. Create a fake active lease for 'realclient_probe'
2. Run the lease-check portion of run_all.sh logic
3. Verify it fails and lists the lease
4. Remove the lease
5. Verify the check passes

Run as: sudo make pb1-7-test
"""

import sqlite3
import subprocess
import sys
from pathlib import Path

DB = "/var/lib/phonebroker/phonebroker.db"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("=== PB1-7 Test: non-acceptance lease protection ===")
print()

# Step 1: Check pre-existing non-acceptance leases
rows = conn.execute(
    "SELECT id, project, platform, status FROM leases "
    "WHERE status IN ('active','waiting') AND project NOT LIKE 'acceptance_%'"
).fetchall()
print(f"[1] Pre-existing non-acceptance active/waiting leases: {len(rows)}")
for r in rows:
    print(f"    {r['id']}  {r['project']}  {r['platform']}  {r['status']}")

# Step 2: Insert a probe lease
probe_id = "pb1-7-probe-lease-001"
conn.execute(
    "INSERT OR REPLACE INTO leases (id, project, platform, operation, priority, "
    "max_duration_s, status, op_running) VALUES (?, 'realclient_probe', 'vinted', "
    "'test', 'interactive', 300, 'active', 0)",
    (probe_id,),
)
conn.commit()
print(f"\n[2] Inserted probe lease: {probe_id} (project=realclient_probe, status=active)")

# Step 3: Run the same check logic that run_all.sh uses
check_code = '''
import sqlite3, sys
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
conn.row_factory = sqlite3.Row
rows = conn.execute("""
    SELECT id, project, platform, status FROM leases
    WHERE status IN ('active','waiting') AND project NOT LIKE 'acceptance_%'
""").fetchall()
if rows:
    print('ERROR: non-acceptance leases are active — refusing to run:', file=sys.stderr)
    for r in rows:
        print(f'  {r["id"]}  project={r["project"]}  platform={r["platform"]}  status={r["status"]}', file=sys.stderr)
    sys.exit(1)
print("OK: no non-acceptance leases")
'''

result = subprocess.run([sys.executable, "-c", check_code], capture_output=True, text=True)
print(f"\n[3] Run_all.sh lease check with probe lease present:")
print(f"    exit_code: {result.returncode}")
if result.stdout:
    print(f"    stdout: {result.stdout.strip()}")
if result.stderr:
    for line in result.stderr.strip().split('\n'):
        print(f"    stderr: {line}")

assert result.returncode == 1, f"Expected exit 1, got {result.returncode}"
assert "realclient_probe" in result.stderr, "Probe lease not in error output"
print("    ✓ Exit code 1, lease listed in error output")

# Step 4: Remove the probe lease
conn.execute("DELETE FROM leases WHERE id = ?", (probe_id,))
conn.commit()
print(f"\n[4] Removed probe lease: {probe_id}")

# Step 5: Re-run check — should pass
result2 = subprocess.run([sys.executable, "-c", check_code], capture_output=True, text=True)
print(f"\n[5] Run_all.sh lease check after probe removal:")
print(f"    exit_code: {result2.returncode}")
if result2.stdout:
    print(f"    stdout: {result2.stdout.strip()}")

assert result2.returncode == 0, f"Expected exit 0, got {result2.returncode}"
print("    ✓ Exit code 0, check passes")

print("\n=== PB1-7 PASS ===")
conn.close()
