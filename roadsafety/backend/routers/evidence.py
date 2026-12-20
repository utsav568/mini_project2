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
