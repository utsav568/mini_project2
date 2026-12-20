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
from ..models import Dispatch, Hospital, Incident, Vehicle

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
