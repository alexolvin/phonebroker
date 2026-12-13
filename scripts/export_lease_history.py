#!/usr/bin/env python3
"""Export lease journal (history) from the broker DB as JSON.

Usage:
    python3 scripts/export_lease_history.py [--db PATH] [--project PREFIX] [--out DIR]

Defaults:
    --db /var/lib/phonebroker/phonebroker.db
    --project acceptance_
    --out evidence/PB1/
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="/var/lib/phonebroker/phonebroker.db")
    p.add_argument("--project", default="acceptance_", help="Project prefix filter")
    p.add_argument("--out", default="evidence/PB1/", help="Output directory")
    args = p.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"ERROR: DB not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        "SELECT id, project, platform, status, acquired_at, ended_at "
        "FROM leases WHERE project LIKE ? ORDER BY acquired_at DESC",
        (args.project + "%",),
    ).fetchall()

    if not rows:
        print(f"No leases found for project prefix '{args.project}%'")
        sys.exit(0)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    export = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "db": str(db_path),
        "filter": f"project LIKE '{args.project}%'",
        "leases": [],
    }

    for r in rows:
        lease_id = r["id"]
        journal = conn.execute(
            "SELECT action, result, duration_ms, created_at FROM journal "
            "WHERE lease_id = ? ORDER BY created_at ASC, id ASC",
            (lease_id,),
        ).fetchall()

        lease_record = {
            "id": lease_id,
            "project": r["project"],
            "platform": r["platform"],
            "status": r["status"],
            "acquired_at": r["acquired_at"],
            "ended_at": r["ended_at"],
            "journal": [
                {
                    "action": j["action"],
                    "result": j["result"],
                    "duration_ms": j["duration_ms"],
                    "created_at": j["created_at"],
                }
                for j in journal
            ],
        }
        export["leases"].append(lease_record)

        # Also save individual file
        safe_id = lease_id.replace("-", "")[:12]
        out_file = out_dir / f"lease_history_{safe_id}.json"
        with open(out_file, "w") as f:
            json.dump(lease_record, f, indent=2)
        print(f"  exported: {out_file.name} ({len(journal)} journal entries)")

    manifest = out_dir / "lease_history_export.json"
    with open(manifest, "w") as f:
        json.dump(export, f, indent=2)
    print(f"  manifest: {manifest.name} ({len(rows)} lease(s))")

    conn.close()


if __name__ == "__main__":
    main()
