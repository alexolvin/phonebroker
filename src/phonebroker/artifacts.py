"""Artifact storage for dev operations.

Artifacts are stored in {data_dir}/artifacts/{lease_id}/{seq:04d}_{op}.{ext}.
Each artifact's sha256 is recorded in the lease journal.
Cleanup removes artifacts older than artifact_retention_days.
"""

import hashlib
import shutil
import time
from pathlib import Path
from typing import Iterator

from phonebroker.config import load_config, get_data_dir


def artifact_dir(lease_id: str) -> Path:
    """The artifact directory for a lease."""
    d = get_data_dir() / "artifacts" / lease_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _next_seq(lease_id: str) -> int:
    """Get the next sequence number for a lease's artifacts."""
    d = get_data_dir() / "artifacts" / lease_id
    if not d.exists():
        return 1
    existing = list(d.iterdir())
    return len(existing) + 1


def save_artifact(
    lease_id: str,
    op_name: str,
    data: bytes,
    ext: str,
) -> tuple[Path, str]:
    """Save artifact data to disk. Returns (path, sha256_hex)."""
    d = artifact_dir(lease_id)
    seq = _next_seq(lease_id)
    filename = f"{seq:04d}_{op_name}.{ext}"
    path = d / filename
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    return path, sha


def save_artifact_file(
    lease_id: str,
    op_name: str,
    src_path: str | Path,
    ext: str | None = None,
) -> tuple[Path, str]:
    """Move a local file into the artifact directory. Returns (path, sha256_hex)."""
    src = Path(src_path)
    if ext is None:
        ext = src.suffix.lstrip(".") or "bin"
    d = artifact_dir(lease_id)
    seq = _next_seq(lease_id)
    filename = f"{seq:04d}_{op_name}.{ext}"
    dest = d / filename
    shutil.move(str(src), str(dest))
    data = dest.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    return dest, sha


def list_artifacts(lease_id: str) -> list[dict[str, str]]:
    """List all artifacts for a lease."""
    d = get_data_dir() / "artifacts" / lease_id
    if not d.exists():
        return []
    result = []
    for f in sorted(d.iterdir()):
        if f.is_file():
            result.append({
                "name": f.name,
                "size": str(f.stat().st_size),
            })
    return result


def get_artifact(lease_id: str, name: str) -> tuple[Path, bytes] | None:
    """Get an artifact by name. Returns (path, data) or None."""
    d = get_data_dir() / "artifacts" / lease_id
    path = d / name
    if not path.is_file():
        return None
    return path, path.read_bytes()


def cleanup_expired_artifacts(max_age_days: int | None = None) -> int:
    """Delete artifact directories older than max_age_days. Returns count deleted."""
    if max_age_days is None:
        max_age_days = load_config().dev.artifact_retention_days
    artifacts_root = get_data_dir() / "artifacts"
    if not artifacts_root.exists():
        return 0
    cutoff = time.time() - max_age_days * 86400
    deleted = 0
    for lease_dir in artifacts_root.iterdir():
        if not lease_dir.is_dir():
            continue
        if lease_dir.stat().st_mtime < cutoff:
            shutil.rmtree(lease_dir)
            deleted += 1
    return deleted


def cleanup_lease_artifacts(lease_id: str) -> None:
    """Remove all artifacts for a specific lease."""
    d = get_data_dir() / "artifacts" / lease_id
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
