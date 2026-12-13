"""Lease API endpoints."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from phonebroker import db, lease
from phonebroker.api.auth import require_project
from phonebroker import maintenance
from phonebroker.config import load_config
from phonebroker.exceptions import PlatformUnavailableError

router = APIRouter()


class LeaseRequest(BaseModel):
    platform: str
    operation: str
    priority: Literal["interactive", "background"]
    max_duration_s: int

    model_config = {"extra": "forbid"}  # project in body → 422


@router.post("/lease", status_code=201)
async def create_lease(body: LeaseRequest, request: Request):
    """Request a new lease. Always HTTP 201; body status is active or waiting."""
    project = require_project(request)

    if maintenance.is_active(request.app.state.db):
        raise HTTPException(status_code=423, detail="maintenance")

    # Dev pseudo-platform: client must be in dev.allowed_clients
    cfg = load_config()
    if cfg.is_dev_platform(body.platform) and not cfg.is_dev_client(project):
        raise HTTPException(
            status_code=403,
            detail=f"Client '{project}' not in dev.allowed_clients",
        )

    conn = request.app.state.db
    try:
        lease_id, status = lease.request_lease(
            conn,
            project=project,
            platform=body.platform,
            operation=body.operation,
            priority=body.priority,
            max_duration_s=body.max_duration_s,
        )
    except PlatformUnavailableError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except lease.PhoneUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if status == "waiting":
        return {"id": lease_id, "status": "waiting"}
    return {"id": lease_id, "status": "active"}


def _waiting_queue_entry(conn, lease_id: str, project: str):
    """Queue entry for a waiting lease (its API id is the queue entry id)."""
    row = conn.execute(
        "SELECT * FROM queue WHERE id=? AND status='waiting'", (lease_id,)
    ).fetchone()
    if row is None or row["project"] != project:
        return None
    return row


@router.get("/lease/{lease_id}")
async def get_lease(lease_id: str, request: Request):
    """Get lease status (active, completed, or waiting in queue)."""
    project = require_project(request)
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is not None:
        if row["project"] != project:
            raise HTTPException(status_code=404, detail="Lease not found")
        return dict(row)
    qrow = _waiting_queue_entry(conn, lease_id, project)
    if qrow is not None:
        return {
            "id": qrow["id"],
            "project": qrow["project"],
            "platform": qrow["platform"],
            "operation": qrow["operation"],
            "priority": qrow["priority"],
            "max_duration_s": qrow["max_duration_s"],
            "status": "waiting",
        }
    raise HTTPException(status_code=404, detail="Lease not found")


@router.delete("/lease/{lease_id}")
async def delete_lease(lease_id: str, request: Request):
    """Gracefully complete an active lease, or cancel a waiting one."""
    project = require_project(request)
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is None:
        qrow = _waiting_queue_entry(conn, lease_id, project)
        if qrow is None:
            raise HTTPException(status_code=404, detail="Lease not found")
        db.remove_from_queue(conn, lease_id)
        conn.commit()
        return {"id": lease_id, "status": "cancelled"}
    if row["project"] != project:
        raise HTTPException(status_code=404, detail="Lease not found")
    if row["status"] != "active":
        raise HTTPException(status_code=409, detail=f"Lease is {row['status']}")

    lease.complete_lease(conn, lease_id, project)
    return {"id": lease_id, "status": "completed"}


@router.post("/lease/{lease_id}/heartbeat")
async def heartbeat(lease_id: str, request: Request):
    """Update lease heartbeat."""
    project = require_project(request)
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is None or row["project"] != project:
        raise HTTPException(status_code=404, detail="Lease not found")
    if row["status"] != "active":
        raise HTTPException(status_code=409, detail=f"Lease is {row['status']}")

    db.heartbeat_lease(conn, lease_id)
    conn.commit()
    return {"ok": True}


@router.get("/leases")
async def list_leases(request: Request):
    """List project's leases."""
    project = require_project(request)
    conn = request.app.state.db
    rows = db.get_project_leases(conn, project)
    return [dict(r) for r in rows]


@router.get("/lease/{lease_id}/history")
async def lease_history(lease_id: str, request: Request):
    """Get journal for a lease."""
    project = require_project(request)
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is None or row["project"] != project:
        raise HTTPException(status_code=404, detail="Lease not found")
    entries = db.get_lease_journal(conn, lease_id)
    return [dict(e) for e in entries]
