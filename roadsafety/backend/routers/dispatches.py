"""
roadsafety/backend/routers/dispatches.py
========================================
Dedicated dispatch management, active board, ETA adjustment, hospital reassignment,
notes timeline, and turnaround summary endpoints.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Dispatch, Hospital, Incident, User, Vehicle
from ..security import get_current_user, record_audit

router = APIRouter(prefix="/api/dispatches", tags=["Dispatches"])

ACTIVE_DISPATCH_STATUSES = [
    "Active", "Accepted", "En Route", "On Scene", "Transporting Patient", "At Hospital"
]


def _serialize_dispatch(d: Dispatch) -> dict:
    return {
        "dispatch_id": d.dispatch_id,
        "incident_id": d.incident_id,
        "vehicle_id": d.vehicle_id,
        "driver_id": d.driver_id,
        "assigned_by": d.assigned_by,
        "status": d.status,
        "route_time_min": d.route_time_min,
        "route_distance_km": d.route_distance_km,
        "destination_hospital_id": d.destination_hospital_id,
        "eta_min": d.eta_min,
        "dispatch_notes": d.dispatch_notes,
        "rejection_reason": d.rejection_reason,
        "assigned_at": d.assigned_at.isoformat() if d.assigned_at else None,
        "en_route_at": d.en_route_at.isoformat() if d.en_route_at else None,
        "on_scene_at": d.on_scene_at.isoformat() if d.on_scene_at else None,
        "at_hospital_at": d.at_hospital_at.isoformat() if d.at_hospital_at else None,
        "completed_at": d.completed_at.isoformat() if d.completed_at else None,
    }


@router.get("")
def list_dispatches(
    status: Optional[str] = Query(None),
    incident_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List dispatch records with optional status/incident filters and pagination."""
    query = db.query(Dispatch)
    if status:
        query = query.filter(Dispatch.status == status.strip())
    if incident_id:
        query = query.filter(Dispatch.incident_id == incident_id.strip())
    items = query.order_by(Dispatch.assigned_at.desc()).offset(offset).limit(limit).all()
    return {"count": len(items), "dispatches": [_serialize_dispatch(d) for d in items]}


@router.get("/summary")
def get_dispatch_summary(db: Session = Depends(get_db)):
    """Return dispatch counts by status plus average scene-arrival and total turnaround minutes."""
    items = db.query(Dispatch).all()
    by_status = {}
    resp_mins = []
    turnaround_mins = []
    for d in items:
        by_status[d.status] = by_status.get(d.status, 0) + 1
        if d.assigned_at and d.on_scene_at and d.on_scene_at >= d.assigned_at:
            resp_mins.append((d.on_scene_at - d.assigned_at).total_seconds() / 60.0)
        if d.assigned_at and d.completed_at and d.completed_at >= d.assigned_at:
            turnaround_mins.append((d.completed_at - d.assigned_at).total_seconds() / 60.0)
    return {
        "total_dispatches": len(items),
        "active_dispatches": sum(1 for d in items if d.status in ACTIVE_DISPATCH_STATUSES),
        "by_status": by_status,
        "avg_response_min": round(sum(resp_mins) / len(resp_mins), 2) if resp_mins else 0.0,
        "avg_turnaround_min": round(sum(turnaround_mins) / len(turnaround_mins), 2) if turnaround_mins else 0.0,
    }


@router.get("/active")
def get_active_dispatches(db: Session = Depends(get_db)):
    """Return currently active dispatches ordered by lowest ETA first."""
    items = (
        db.query(Dispatch)
        .filter(Dispatch.status.in_(ACTIVE_DISPATCH_STATUSES))
        .order_by(Dispatch.eta_min.asc(), Dispatch.assigned_at.asc())
        .all()
    )
    return {"count": len(items), "dispatches": [_serialize_dispatch(d) for d in items]}


@router.get("/{dispatch_id}")
def get_dispatch_detail(dispatch_id: str, db: Session = Depends(get_db)):
    """Retrieve a single dispatch record with linked vehicle, incident, and hospital."""
    d = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    veh = db.query(Vehicle).filter(Vehicle.id == d.vehicle_id).first()
    inc = db.query(Incident).filter(Incident.incident_id == d.incident_id).first()
    hosp = (
        db.query(Hospital).filter(Hospital.id == d.destination_hospital_id).first()
        if d.destination_hospital_id else None
    )
    return {
        "dispatch": _serialize_dispatch(d),
        "vehicle_callsign": veh.callsign if veh else None,
        "incident_landmark": inc.landmark if inc else None,
        "hospital_name": hosp.name if hosp else None,
    }


class DispatchETAUpdate(BaseModel):
    eta_min: float


class DispatchHospitalUpdate(BaseModel):
    destination_hospital_id: int


@router.patch("/{dispatch_id}/eta")
def update_dispatch_eta(
    dispatch_id: str,
    payload: DispatchETAUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update live ETA estimate for an active dispatch."""
    d = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    if d.status not in ACTIVE_DISPATCH_STATUSES:
        raise HTTPException(status_code=400, detail=f"Cannot update ETA for dispatch in state '{d.status}'")
    if payload.eta_min <= 0 or payload.eta_min > 300:
        raise HTTPException(status_code=400, detail="eta_min must be in (0, 300]")
    d.eta_min = round(float(payload.eta_min), 1)
    record_audit(db, user.username, user.role, "UPDATE_DISPATCH_ETA", d.dispatch_id, f"eta_min={d.eta_min}")
    db.commit()
    db.refresh(d)
    return {"success": True, "dispatch_id": d.dispatch_id, "eta_min": d.eta_min}


@router.patch("/{dispatch_id}/hospital")
def reassign_dispatch_hospital(
    dispatch_id: str,
    payload: DispatchHospitalUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Reassign destination trauma center for an active dispatch (blocks Diversion hospitals)."""
    d = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    if d.status not in ACTIVE_DISPATCH_STATUSES:
        raise HTTPException(status_code=400, detail=f"Cannot reassign hospital in state '{d.status}'")
    hosp = db.query(Hospital).filter(Hospital.id == payload.destination_hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    if hosp.status == "Diversion":
        raise HTTPException(status_code=400, detail=f"Hospital '{hosp.name}' is currently on Diversion")

    d.destination_hospital_id = hosp.id
    record_audit(db, user.username, user.role, "REASSIGN_HOSPITAL", d.dispatch_id, hosp.name)
    db.commit()
    db.refresh(d)
    return {
        "success": True,
        "dispatch_id": d.dispatch_id,
        "destination_hospital_id": hosp.id,
        "hospital_name": hosp.name,
    }


class DispatchNoteAppend(BaseModel):
    note: str


@router.post("/{dispatch_id}/notes")
def append_dispatch_note(
    dispatch_id: str,
    payload: DispatchNoteAppend,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Append an operator or crew note to a dispatch record."""
    d = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    note_text = (payload.note or "").strip()
    if not note_text:
        raise HTTPException(status_code=400, detail="note cannot be empty")
    ts = datetime.now(timezone.utc).strftime("%H:%M UTC")
    entry = f"[{ts} {user.username}] {note_text}"
    d.dispatch_notes = f"{d.dispatch_notes}\n{entry}".strip() if d.dispatch_notes else entry
    db.commit()
    db.refresh(d)
    return {"success": True, "dispatch_id": d.dispatch_id, "dispatch_notes": d.dispatch_notes}


@router.get("/{dispatch_id}/timeline")
def get_dispatch_timeline(dispatch_id: str, db: Session = Depends(get_db)):
    """Return chronological lifecycle milestone timestamps and leg durations."""
    d = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    milestones = [
        ("assigned", d.assigned_at),
        ("en_route", d.en_route_at),
        ("on_scene", d.on_scene_at),
        ("at_hospital", d.at_hospital_at),
        ("completed", d.completed_at),
    ]
    timeline = [
        {"stage": stage, "timestamp": ts.isoformat() if ts else None}
        for stage, ts in milestones
    ]
    total_min = None
    if d.assigned_at and d.completed_at and d.completed_at >= d.assigned_at:
        total_min = round((d.completed_at - d.assigned_at).total_seconds() / 60.0, 2)
    return {
        "dispatch_id": d.dispatch_id,
        "status": d.status,
        "timeline": timeline,
        "total_duration_min": total_min,
    }
