"""
roadsafety/backend/routers/audit.py
===================================
Dedicated immutable audit trail lookup, action statistics, entity history,
and CSV export endpoints (admin/operator only).
"""

import csv
import io
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import AuditLog, User
from ..security import require_roles

router = APIRouter(prefix="/api/audit", tags=["Audit Trail"])


def _serialize_log(log: AuditLog) -> dict:
    return {
        "id": log.id,
        "timestamp": log.timestamp.isoformat() if log.timestamp else None,
        "username": log.username,
        "role": log.role,
        "action": log.action,
        "target_entity": log.target_entity,
        "details": log.details,
        "ip_address": log.ip_address,
    }


@router.get("/entity/{target_entity}")
def get_entity_audit_history(
    target_entity: str,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Retrieve immutable audit history for a specific target entity."""
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.target_entity == target_entity.strip())
        .order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "target_entity": target_entity.strip(),
        "count": len(logs),
        "logs": [_serialize_log(log) for log in logs],
    }


@router.get("/stats")
def get_audit_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Aggregate audit event counts grouped by action and actor username."""
    total = db.query(AuditLog).count()
    by_action = db.query(AuditLog.action, func.count(AuditLog.id)).group_by(AuditLog.action).all()
    by_user = db.query(AuditLog.username, func.count(AuditLog.id)).group_by(AuditLog.username).all()
    return {
        "total_entries": total,
        "by_action": [{"action": a, "count": c} for a, c in by_action],
        "by_user": [{"username": u, "count": c} for u, c in by_user],
    }


@router.get("/export/csv")
def export_audit_csv(
    action: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Export audit log entries as a downloadable CSV report."""
    query = db.query(AuditLog)
    if action:
        query = query.filter(AuditLog.action == action.strip().upper())
    logs = query.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc()).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Timestamp", "Username", "Role", "Action", "Target Entity", "Details", "IP"])
    for log in logs:
        writer.writerow([
            log.id,
            log.timestamp.isoformat() if log.timestamp else "",
            log.username,
            log.role,
            log.action,
            log.target_entity,
            log.details or "",
            log.ip_address or "",
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=audit_export_{int(datetime.now(timezone.utc).timestamp())}.csv"},
    )
