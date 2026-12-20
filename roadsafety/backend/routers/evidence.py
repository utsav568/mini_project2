"""
roadsafety/backend/routers/evidence.py
======================================
Evidence media cataloging, visual tag curation, cleanup, and summary endpoints
built on top of IncidentEvidence.
"""

import json
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import IncidentEvidence, User
from ..security import record_audit, require_roles

router = APIRouter(prefix="/api/evidence", tags=["Incident Evidence"])


def _parse_tags(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


def _serialize_evidence(ev: IncidentEvidence) -> dict:
    return {
        "id": ev.id,
        "incident_id": ev.incident_id,
        "file_name": ev.file_name,
        "evidence_type": ev.evidence_type,
        "visual_tags": _parse_tags(ev.visual_tags),
        "url": f"/evidence/{ev.file_name}",
        "uploaded_at": ev.uploaded_at.isoformat() if ev.uploaded_at else None,
    }


@router.get("")
def list_evidence(
    incident_id: Optional[str] = Query(None),
    evidence_type: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """List uploaded incident evidence items with optional incident and type filters."""
    query = db.query(IncidentEvidence)
    if incident_id:
        query = query.filter(IncidentEvidence.incident_id == incident_id.strip())
    if evidence_type:
        query = query.filter(IncidentEvidence.evidence_type == evidence_type.strip().lower())
    items = query.order_by(IncidentEvidence.uploaded_at.desc(), IncidentEvidence.id.desc()).limit(limit).all()
    return {"count": len(items), "evidence": [_serialize_evidence(ev) for ev in items]}


class EvidenceTagsUpdate(BaseModel):
    visual_tags: List[str]


@router.get("/summary")
def get_evidence_summary(db: Session = Depends(get_db)):
    """Return evidence totals grouped by media type and unique incident count."""
    items = db.query(IncidentEvidence).all()
    by_type = {}
    incidents = set()
    tagged_count = 0
    for ev in items:
        by_type[ev.evidence_type] = by_type.get(ev.evidence_type, 0) + 1
        incidents.add(ev.incident_id)
        if _parse_tags(ev.visual_tags):
            tagged_count += 1
    return {
        "total_items": len(items),
        "tagged_items": tagged_count,
        "incidents_with_evidence": len(incidents),
        "by_type": by_type,
    }


@router.get("/{evidence_id}")
def get_evidence_detail(evidence_id: int, db: Session = Depends(get_db)):
    """Retrieve metadata for a single incident evidence record."""
    ev = db.query(IncidentEvidence).filter(IncidentEvidence.id == evidence_id).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Evidence item not found")
    return _serialize_evidence(ev)


@router.patch("/{evidence_id}/tags")
def update_evidence_tags(
    evidence_id: int,
    payload: EvidenceTagsUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Replace AI/operator visual tags on an evidence item."""
    ev = db.query(IncidentEvidence).filter(IncidentEvidence.id == evidence_id).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Evidence item not found")
    cleaned = [t.strip() for t in (payload.visual_tags or []) if t and t.strip()]
    ev.visual_tags = json.dumps(cleaned)
    record_audit(db, user.username, user.role, "UPDATE_EVIDENCE_TAGS", str(ev.id), ", ".join(cleaned))
    db.commit()
    db.refresh(ev)
    return {"success": True, "evidence": _serialize_evidence(ev)}


@router.delete("/{evidence_id}")
def delete_evidence(
    evidence_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Remove an evidence metadata record and delete its stored file if present."""
    ev = db.query(IncidentEvidence).filter(IncidentEvidence.id == evidence_id).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Evidence item not found")
    file_removed = False
    if ev.file_path:
        try:
            fp = Path(ev.file_path)
            if fp.exists() and fp.is_file():
                fp.unlink()
                file_removed = True
        except Exception:
            file_removed = False
    file_name = ev.file_name
    db.delete(ev)
    record_audit(db, admin.username, admin.role, "DELETE_EVIDENCE", str(evidence_id), file_name)
    db.commit()
    return {"success": True, "deleted_id": evidence_id, "file_removed": file_removed}
