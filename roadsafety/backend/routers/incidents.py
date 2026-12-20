"""
roadsafety/backend/routers/incidents.py
=======================================
Incident intake, AI triage integration, verification, lifecycle tracking,
and evidence attachment endpoints.
"""

import math
import os
import json
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, List
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db, BASE_DIR
from ..models import Incident, IncidentEvidence, AIAnalysis, IncidentHistory, Vehicle, Dispatch
from ..schemas import IncidentPublicCreate, IncidentResponse, IncidentVerifyRequest, IncidentUpdateStatus
from ..security import get_current_user_optional, get_current_user, require_roles, record_audit
from ..websocket_manager import ws_manager

# Re-use existing AI and Routing engines
import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.triage_engine import IntelligentTriageEngine
from modules.routing_engine import GraphRoutingEngine

router = APIRouter(prefix="/api/incidents", tags=["Incidents"])

_triage_engine = IntelligentTriageEngine()
_routing_engine = GraphRoutingEngine(seed=42)

EVIDENCE_DIR = BASE_DIR / "data" / "evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_EVIDENCE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".avi"}
MAX_EVIDENCE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_VERIFY_STATUSES = ("Verified", "Rejected")
ALLOWED_SEVERITIES = ("Critical", "Severe", "Moderate", "Minor", "Low")


class IncidentPriorityOverride(BaseModel):
    severity: Optional[str] = None
    urgency_index: Optional[float] = None
    golden_hour_sla_min: Optional[float] = None
    reason: Optional[str] = "Manual operator triage override"


def sanitize_evidence_filename(raw_filename: Optional[str]) -> str:
    """Strip directory traversal components and validate allowed file extension."""
    base_name = Path(raw_filename or "").name
    if not base_name or base_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid evidence filename")
    ext = Path(base_name).suffix.lower()
    if ext not in ALLOWED_EVIDENCE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension '{ext}'. Allowed: {sorted(ALLOWED_EVIDENCE_EXTENSIONS)}",
        )
    safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in Path(base_name).stem)[:64]
    return f"{safe_stem or 'evidence'}{ext}"


def generate_incident_id(db: Optional[Session] = None) -> str:
    today = datetime.now(timezone.utc).strftime('%Y%m%d')
    for _ in range(20):
        rand_code = secrets.randbelow(90000) + 10000
        candidate = f"INC-{today}-{rand_code}"
        if db is not None:
            if not db.query(Incident).filter(Incident.incident_id == candidate).first():
                return candidate
        else:
            return candidate
    return f"INC-{today}-{uuid.uuid4().hex[:6].upper()}"


@router.post("", response_model=IncidentResponse)
async def report_incident(
    payload: IncidentPublicCreate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user_optional)
):
    """
    Public emergency reporting endpoint.
    Performs on-device AI classification, entity extraction, GPS road-snapping,
    database persistence, and live WebSocket broadcast to Control Room.
    """
    if not payload.witness_statement or not payload.witness_statement.strip():
        raise HTTPException(status_code=400, detail="Accident statement cannot be empty")
    if not (-90.0 <= payload.latitude <= 90.0) or not (-180.0 <= payload.longitude <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Invalid GPS coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )

    # 1. AI Triage Analysis
    triage = _triage_engine.analyze(
        witness_text=payload.witness_statement,
        visual_tags=payload.visual_tags,
    )

    category = payload.category or triage.top_label
    urgency_index = triage.urgency_index
    golden_hour_sla = triage.golden_hour_sla_min
    severity = triage.severity_level

    # Extract entities
    veh_count = payload.vehicles_count or 1
    cas_count = payload.reported_casualties or 0
    if "vehicle_count" in triage.entities and veh_count == 1:
        try:
            veh_count = int(triage.entities["vehicle_count"][0])
        except Exception:
            pass
    if "casualty_count" in triage.entities and cas_count == 0:
        try:
            cas_count = int(triage.entities["casualty_count"][0])
        except Exception:
            pass

    # 2. GPS Snapping to Municipal Grid
    snapped_node = _routing_engine.find_nearest_node(payload.latitude, payload.longitude)
    landmark = _routing_engine.get_node_label(snapped_node)

    inc_id = generate_incident_id(db)
    reasoning = (
        f"AI classified as '{category}' with Urgency Index {urgency_index:.2f}/10.00 ({severity}). "
        f"Detected {veh_count} vehicles and {cas_count} casualties. "
        f"Recommended units: {', '.join(triage.recommended_units)}."
    )

    # 3. Create Incident Record
    username = user.username if user else "citizen_public"
    incident = Incident(
        incident_id=inc_id,
        witness_name=payload.witness_name or "Anonymous Citizen",
        witness_phone=payload.witness_phone or "N/A",
        witness_statement=payload.witness_statement,
        category=category,
        severity=severity,
        latitude=payload.latitude,
        longitude=payload.longitude,
        grid_node=snapped_node,
        landmark=landmark,
        status="Reported",
        urgency_index=urgency_index,
        golden_hour_sla_min=golden_hour_sla,
        ai_analysis_reasoning=reasoning,
        extracted_entities=json.dumps(triage.entities),
        recommended_units=json.dumps(triage.recommended_units),
        vehicles_involved=veh_count,
        casualties_count=cas_count,
        hazards_detected=json.dumps(payload.hazards or []),
        reported_by=username,
    )
    db.add(incident)

    # 4. Create AI Analysis Record
    ai_record = AIAnalysis(
        incident_id=inc_id,
        category=category,
        vehicle_count=veh_count,
        reported_casualties=cas_count,
        fire_mentioned="Fire/Explosion" in category or "fire" in payload.witness_statement.lower(),
        hazard_level="High" if urgency_index >= 7.0 else "Moderate",
        severity=severity,
        recommended_resources=json.dumps(triage.recommended_units),
        explanation=reasoning,
        confidence_score=0.88,
    )
    db.add(ai_record)

    # 5. History Record
    history = IncidentHistory(
        incident_id=inc_id,
        status_from=None,
        status_to="Reported",
        changed_by=username,
        notes="Incident reported via Public Citizen Portal",
    )
    db.add(history)
    db.commit()
    db.refresh(incident)

    # 6. WebSocket Broadcast to Control Room & Dashboards
    await ws_manager.broadcast("INCIDENT_REPORTED", {
        "incident_id": incident.incident_id,
        "category": incident.category,
        "severity": incident.severity,
        "landmark": incident.landmark,
        "latitude": incident.latitude,
        "longitude": incident.longitude,
        "urgency_index": incident.urgency_index,
        "status": incident.status,
        "created_at": incident.created_at.isoformat(),
    })

    return incident


@router.get("", response_model=List[IncidentResponse])
def get_incidents(
    status_filter: Optional[str] = Query(None, alias="status"),
    category_filter: Optional[str] = Query(None, alias="category"),
    search: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db)
):
    """List incidents with optional filtering by status, category, search term, and pagination."""
    query = db.query(Incident)
    if status_filter:
        query = query.filter(Incident.status == status_filter)
    if category_filter:
        query = query.filter(Incident.category == category_filter)
    if search:
        s = f"%{search}%"
        query = query.filter(
            (Incident.incident_id.ilike(s)) |
            (Incident.witness_statement.ilike(s)) |
            (Incident.landmark.ilike(s))
        )
    return query.order_by(Incident.created_at.desc()).offset(offset).limit(limit).all()


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@router.get("/nearby")
def get_nearby_incidents(
    latitude: float = Query(..., description="Center latitude"),
    longitude: float = Query(..., description="Center longitude"),
    radius_km: float = Query(2.0, gt=0.0, le=100.0, description="Search radius in km"),
    active_only: bool = Query(True, description="Exclude Resolved/Cancelled/Rejected incidents"),
    db: Session = Depends(get_db),
):
    """Find incidents within a haversine radius to help detect duplicate reports or clusters."""
    if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Invalid GPS coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )
    query = db.query(Incident)
    if active_only:
        query = query.filter(~Incident.status.in_(["Resolved", "Cancelled", "Rejected"]))
    matches = []
    for inc in query.all():
        dist_km = _haversine_km(latitude, longitude, inc.latitude, inc.longitude)
        if dist_km <= radius_km:
            matches.append({
                "incident_id": inc.incident_id,
                "category": inc.category,
                "severity": inc.severity,
                "status": inc.status,
                "urgency_index": inc.urgency_index,
                "landmark": inc.landmark,
                "latitude": inc.latitude,
                "longitude": inc.longitude,
                "distance_km": round(dist_km, 2),
                "created_at": inc.created_at.isoformat() if inc.created_at else None,
            })
    matches.sort(key=lambda item: item["distance_km"])
    return {
        "center": {"latitude": latitude, "longitude": longitude},
        "radius_km": radius_km,
        "count": len(matches),
        "incidents": matches,
    }


class BulkIncidentStatusUpdate(BaseModel):
    incident_ids: List[str]
    status: str
    notes: Optional[str] = "Bulk status update by operator"


@router.post("/bulk-status")
def bulk_update_incident_status(
    payload: BulkIncidentStatusUpdate,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Apply a status transition across up to 50 incidents in one batch."""
    if not payload.incident_ids:
        raise HTTPException(status_code=400, detail="incident_ids cannot be empty")
    if len(payload.incident_ids) > 50:
        raise HTTPException(status_code=400, detail="Maximum 50 incidents per bulk update")
    target_status = (payload.status or "").strip()
    if not target_status:
        raise HTTPException(status_code=400, detail="status is required")

    updated = []
    missing = []
    for inc_id in payload.incident_ids:
        inc = db.query(Incident).filter(Incident.incident_id == inc_id).first()
        if not inc:
            missing.append(inc_id)
            continue
        old_status = inc.status
        inc.status = target_status
        db.add(IncidentHistory(
            incident_id=inc_id,
            status_from=old_status,
            status_to=target_status,
            changed_by=user.username,
            notes=payload.notes,
        ))
        updated.append(inc_id)

    record_audit(db, user.username, user.role, "BULK_INCIDENT_STATUS", target_status, f"updated={len(updated)}")
    db.commit()
    return {"success": True, "updated_count": len(updated), "updated": updated, "missing": missing}


@router.get("/stats")
def get_incident_stats(db: Session = Depends(get_db)):
    """Return quick operational totals: active, resolved, casualties, and average urgency."""
    items = db.query(Incident).all()
    total = len(items)
    resolved = sum(1 for i in items if i.status == "Resolved")
    cancelled = sum(1 for i in items if i.status in ("Cancelled", "Rejected"))
    active = total - resolved - cancelled
    avg_urgency = round(sum(float(i.urgency_index or 0.0) for i in items) / total, 2) if total else 0.0
    total_casualties = sum(int(i.casualties_count or 0) for i in items)
    return {
        "total": total,
        "active": active,
        "resolved": resolved,
        "cancelled_or_rejected": cancelled,
        "resolution_rate_pct": round((resolved / total) * 100.0, 1) if total else 0.0,
        "avg_urgency_index": avg_urgency,
        "total_casualties": total_casualties,
    }


@router.get("/by-landmark")
def get_incidents_by_landmark(
    limit: int = Query(15, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Aggregate incident counts and average urgency grouped by landmark."""
    buckets = {}
    for inc in db.query(Incident).all():
        key = inc.landmark or "Unknown"
        if key not in buckets:
            buckets[key] = {"landmark": key, "count": 0, "urgency_sum": 0.0, "casualties": 0}
        b = buckets[key]
        b["count"] += 1
        b["urgency_sum"] += float(inc.urgency_index or 0.0)
        b["casualties"] += int(inc.casualties_count or 0)
    ranked = [
        {
            "landmark": b["landmark"],
            "count": b["count"],
            "avg_urgency_index": round(b["urgency_sum"] / b["count"], 2),
            "total_casualties": b["casualties"],
        }
        for b in buckets.values()
    ]
    ranked.sort(key=lambda item: (item["count"], item["avg_urgency_index"]), reverse=True)
    return {"count": len(ranked[:limit]), "landmarks": ranked[:limit]}


@router.get("/priority-queue")
def get_priority_queue(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Return active incidents ranked by urgency with live golden-hour SLA status."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    active = (
        db.query(Incident)
        .filter(~Incident.status.in_(["Resolved", "Cancelled", "Rejected"]))
        .order_by(Incident.urgency_index.desc(), Incident.created_at.asc())
        .limit(limit)
        .all()
    )
    items = []
    breached_count = 0
    at_risk_count = 0
    for inc in active:
        sla_min = float(inc.golden_hour_sla_min or 15.0)
        elapsed_min = 0.0
        if inc.created_at:
            elapsed_min = max(0.0, (now - inc.created_at).total_seconds() / 60.0)
        remaining_min = round(sla_min - elapsed_min, 1)
        if elapsed_min >= sla_min:
            sla_status = "Breached"
            breached_count += 1
        elif elapsed_min >= sla_min * 0.75:
            sla_status = "At Risk"
            at_risk_count += 1
        else:
            sla_status = "On Track"

        items.append({
            "incident_id": inc.incident_id,
            "category": inc.category,
            "severity": inc.severity,
            "status": inc.status,
            "urgency_index": round(float(inc.urgency_index or 0.0), 2),
            "landmark": inc.landmark,
            "casualties_count": inc.casualties_count,
            "golden_hour_sla_min": sla_min,
            "elapsed_min": round(elapsed_min, 1),
            "remaining_min": remaining_min,
            "sla_status": sla_status,
            "created_at": inc.created_at.isoformat() if inc.created_at else None,
        })

    return {
        "count": len(items),
        "breached_count": breached_count,
        "at_risk_count": at_risk_count,
        "queue": items,
    }


@router.get("/{incident_id}/history")
def get_incident_history(incident_id: str, db: Session = Depends(get_db)):
    """Retrieve chronological status transition timeline for an incident."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    events = (
        db.query(IncidentHistory)
        .filter(IncidentHistory.incident_id == incident_id)
        .order_by(IncidentHistory.timestamp.asc(), IncidentHistory.id.asc())
        .all()
    )
    return {
        "incident_id": incident_id,
        "current_status": inc.status,
        "count": len(events),
        "history": [
            {
                "id": e.id,
                "status_from": e.status_from,
                "status_to": e.status_to,
                "changed_by": e.changed_by,
                "notes": e.notes,
                "timestamp": e.timestamp.isoformat() if e.timestamp else None,
            }
            for e in events
        ],
    }


@router.get("/{incident_id}")
def get_incident_detail(incident_id: str, db: Session = Depends(get_db)):
    """Retrieve full incident details including AI analysis, evidence, and dispatches."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    evidence = db.query(IncidentEvidence).filter(IncidentEvidence.incident_id == incident_id).all()
    ai_record = db.query(AIAnalysis).filter(AIAnalysis.incident_id == incident_id).first()
    dispatches = db.query(Dispatch).filter(Dispatch.incident_id == incident_id).all()
    history = db.query(IncidentHistory).filter(IncidentHistory.incident_id == incident_id).order_by(IncidentHistory.timestamp.asc()).all()

    return {
        "incident": inc,
        "evidence": evidence,
        "ai_analysis": ai_record,
        "dispatches": dispatches,
        "history": history,
    }


@router.post("/{incident_id}/verify")
async def verify_incident(
    incident_id: str,
    payload: IncidentVerifyRequest,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"]))
):
    """Control Room Operator verifies or rejects an incoming public incident."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")

    if payload.status not in ALLOWED_VERIFY_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid verification status '{payload.status}'. Must be one of {ALLOWED_VERIFY_STATUSES}",
        )

    old_status = inc.status
    inc.status = payload.status  # "Verified" or "Rejected"
    inc.verified_by = user.username
    inc.verification_reason = payload.verification_reason

    history = IncidentHistory(
        incident_id=incident_id,
        status_from=old_status,
        status_to=inc.status,
        changed_by=user.username,
        notes=payload.verification_reason,
    )
    db.add(history)
    record_audit(db, user.username, user.role, "VERIFY_INCIDENT", incident_id, f"Transitioned to {inc.status}")
    db.commit()

    await ws_manager.broadcast("INCIDENT_VERIFIED", {
        "incident_id": incident_id,
        "status": inc.status,
        "verified_by": user.username,
        "reason": payload.verification_reason,
    })

    return {"success": True, "incident_id": incident_id, "status": inc.status}


@router.patch("/{incident_id}/priority")
async def override_incident_priority(
    incident_id: str,
    payload: IncidentPriorityOverride,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Allow authorized operators to manually override incident severity, urgency, or SLA."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")

    if payload.severity is None and payload.urgency_index is None and payload.golden_hour_sla_min is None:
        raise HTTPException(status_code=400, detail="Provide at least one field to update")

    changes = []
    if payload.severity is not None:
        if payload.severity not in ALLOWED_SEVERITIES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid severity '{payload.severity}'. Must be one of {ALLOWED_SEVERITIES}",
            )
        changes.append(f"severity: {inc.severity} -> {payload.severity}")
        inc.severity = payload.severity

    if payload.urgency_index is not None:
        if not (1.0 <= payload.urgency_index <= 10.0):
            raise HTTPException(status_code=400, detail="urgency_index must be between 1.0 and 10.0")
        changes.append(f"urgency: {inc.urgency_index:.2f} -> {payload.urgency_index:.2f}")
        inc.urgency_index = round(float(payload.urgency_index), 2)

    if payload.golden_hour_sla_min is not None:
        if payload.golden_hour_sla_min <= 0 or payload.golden_hour_sla_min > 240:
            raise HTTPException(status_code=400, detail="golden_hour_sla_min must be in (0, 240]")
        changes.append(f"sla_min: {inc.golden_hour_sla_min} -> {payload.golden_hour_sla_min}")
        inc.golden_hour_sla_min = round(float(payload.golden_hour_sla_min), 1)

    summary = "; ".join(changes)
    note = f"{payload.reason or 'Manual override'} ({summary})"
    db.add(IncidentHistory(
        incident_id=incident_id,
        status_from=inc.status,
        status_to=inc.status,
        changed_by=user.username,
        notes=note,
    ))
    record_audit(db, user.username, user.role, "OVERRIDE_PRIORITY", incident_id, summary)
    db.commit()
    db.refresh(inc)

    await ws_manager.broadcast("INCIDENT_PRIORITY_UPDATED", {
        "incident_id": inc.incident_id,
        "severity": inc.severity,
        "urgency_index": inc.urgency_index,
        "golden_hour_sla_min": inc.golden_hour_sla_min,
        "updated_by": user.username,
    })

    return {
        "success": True,
        "incident_id": inc.incident_id,
        "severity": inc.severity,
        "urgency_index": inc.urgency_index,
        "golden_hour_sla_min": inc.golden_hour_sla_min,
    }


class IncidentWitnessUpdate(BaseModel):
    witness_name: Optional[str] = None
    witness_phone: Optional[str] = None


@router.patch("/{incident_id}/witness")
def update_incident_witness(
    incident_id: str,
    payload: IncidentWitnessUpdate,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Update witness contact details on an existing incident."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    if payload.witness_name is None and payload.witness_phone is None:
        raise HTTPException(status_code=400, detail="Provide witness_name or witness_phone")
    if payload.witness_name is not None:
        inc.witness_name = payload.witness_name.strip() or "Anonymous Citizen"
    if payload.witness_phone is not None:
        inc.witness_phone = payload.witness_phone.strip() or "N/A"
    record_audit(db, user.username, user.role, "UPDATE_WITNESS", incident_id, f"{inc.witness_name} ({inc.witness_phone})")
    db.commit()
    db.refresh(inc)
    return {
        "success": True,
        "incident_id": inc.incident_id,
        "witness_name": inc.witness_name,
        "witness_phone": inc.witness_phone,
    }


class IncidentReopenRequest(BaseModel):
    reason: Optional[str] = "Reopened by operator"


@router.post("/{incident_id}/reopen")
async def reopen_incident(
    incident_id: str,
    payload: IncidentReopenRequest,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Reopen a Resolved, Cancelled, or Rejected incident back to Verified status."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    if inc.status not in ("Resolved", "Cancelled", "Rejected"):
        raise HTTPException(
            status_code=400,
            detail=f"Incident in status '{inc.status}' is already active and cannot be reopened",
        )
    old_status = inc.status
    inc.status = "Verified"
    reason = (payload.reason or "Reopened by operator").strip()
    db.add(IncidentHistory(
        incident_id=incident_id,
        status_from=old_status,
        status_to="Verified",
        changed_by=user.username,
        notes=reason,
    ))
    record_audit(db, user.username, user.role, "REOPEN_INCIDENT", incident_id, f"{old_status} -> Verified: {reason}")
    db.commit()
    await ws_manager.broadcast("INCIDENT_STATUS_UPDATED", {
        "incident_id": incident_id,
        "status": "Verified",
        "updated_by": user.username,
    })
    return {"success": True, "incident_id": incident_id, "previous_status": old_status, "status": "Verified"}


@router.patch("/{incident_id}/status")
async def update_status(
    incident_id: str,
    payload: IncidentUpdateStatus,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """Update incident status throughout emergency rescue lifecycle."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")

    old_status = inc.status
    inc.status = payload.status

    if payload.status in ("Resolved", "Cancelled"):
        # Release any assigned vehicles
        vehicles = db.query(Vehicle).filter(Vehicle.active_incident_id == incident_id).all()
        for v in vehicles:
            v.status = "Available"
            v.active_incident_id = None

        dispatches = db.query(Dispatch).filter(
            Dispatch.incident_id == incident_id,
            Dispatch.status.in_(["Active", "En Route", "On Scene", "Transporting Patient", "At Hospital"])
        ).all()
        for d in dispatches:
            d.status = "Completed" if payload.status == "Resolved" else "Cancelled"
            d.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    history = IncidentHistory(
        incident_id=incident_id,
        status_from=old_status,
        status_to=payload.status,
        changed_by=user.username,
        notes=payload.notes,
    )
    db.add(history)
    db.commit()

    await ws_manager.broadcast("INCIDENT_STATUS_UPDATED", {
        "incident_id": incident_id,
        "status": payload.status,
        "updated_by": user.username,
    })

    return {"success": True, "incident_id": incident_id, "status": payload.status}


@router.post("/{incident_id}/evidence")
async def upload_evidence(
    incident_id: str,
    file: UploadFile = File(...),
    visual_tags: Optional[str] = Form("[]"),
    db: Session = Depends(get_db)
):
    """Upload photo or video evidence for an active incident."""
    inc = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")

    safe_name = sanitize_evidence_filename(file.filename)
    content = await file.read()
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(content) > MAX_EVIDENCE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds maximum allowed size of 10 MB")

    filename = f"{incident_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_name}"
    filepath = EVIDENCE_DIR / filename

    with open(filepath, "wb") as f:
        f.write(content)

    evidence = IncidentEvidence(
        incident_id=incident_id,
        file_name=filename,
        file_path=str(filepath),
        evidence_type="video" if filename.lower().endswith((".mp4", ".mov", ".avi")) else "photo",
        visual_tags=visual_tags,
    )
    db.add(evidence)
    db.commit()
    db.refresh(evidence)

    return {"success": True, "evidence_id": evidence.id, "file_name": filename}
