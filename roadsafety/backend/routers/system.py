"""
roadsafety/backend/routers/system.py
====================================
System liveness/readiness probes, database table diagnostics, runtime metadata,
and configurable alert threshold settings.
"""

import platform
import sys
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from typing import Optional

from ..database import engine, get_db
from ..security import require_roles
from ..models import (
    AIAnalysis,
    AuditLog,
    BedReservation,
    CitizenProfile,
    Dispatch,
    Driver,
    Hospital,
    HospitalBed,
    Incident,
    IncidentEvidence,
    IncidentHistory,
    Notification,
    PatientHandoff,
    User,
    V2XMeshNode,
    V2XRelayLog,
    Vehicle,
    VehicleLocation,
)

router = APIRouter(prefix="/api/system", tags=["System & Diagnostics"])


@router.get("/live")
def liveness_probe():
    """Lightweight liveness probe confirming the API process is responsive."""
    return {"status": "alive", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.get("/ready")
def readiness_probe(db: Session = Depends(get_db)):
    """Readiness probe verifying live database connectivity."""
    try:
        db.execute(text("SELECT 1"))
        return {
            "status": "ready",
            "database": engine.name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "error": str(exc)},
        )


@router.get("/db-stats")
def get_database_stats(db: Session = Depends(get_db)):
    """Return live row counts across all core relational tables."""
    models = {
        "users": User,
        "citizen_profiles": CitizenProfile,
        "incidents": Incident,
        "incident_evidence": IncidentEvidence,
        "incident_history": IncidentHistory,
        "ai_analyses": AIAnalysis,
        "emergency_vehicles": Vehicle,
        "drivers": Driver,
        "dispatches": Dispatch,
        "vehicle_locations": VehicleLocation,
        "hospitals": Hospital,
        "hospital_beds": HospitalBed,
        "hospital_bed_reservations": BedReservation,
        "patient_handoffs": PatientHandoff,
        "notifications": Notification,
        "v2x_mesh_nodes": V2XMeshNode,
        "v2x_relay_logs": V2XRelayLog,
        "audit_logs": AuditLog,
    }
    counts = {name: db.query(model).count() for name, model in models.items()}
    return {
        "database_engine": engine.name,
        "total_tables": len(counts),
        "total_rows": sum(counts.values()),
        "tables": counts,
    }


@router.get("/info")
def get_system_info(request: Request):
    """Return service version, runtime details, and registered API route count."""
    route_count = len([r for r in request.app.routes if getattr(r, "path", "").startswith("/api/")])
    return {
        "service": "GuardianNodes RoadSoS Central API",
        "version": request.app.version,
        "python_version": sys.version.split()[0],
        "platform": platform.system(),
        "database_engine": engine.name,
        "api_routes_count": route_count,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


_alert_thresholds = {
    "low_fuel_pct": 25,
    "icu_critical_free_beds": 2,
    "sla_risk_ratio": 0.75,
    "critical_urgency_min": 7.5,
}


class AlertThresholdsUpdate(BaseModel):
    low_fuel_pct: Optional[int] = None
    icu_critical_free_beds: Optional[int] = None
    sla_risk_ratio: Optional[float] = None
    critical_urgency_min: Optional[float] = None


@router.get("/thresholds")
def get_alert_thresholds():
    """Return active operational alert threshold settings."""
    return dict(_alert_thresholds)


@router.patch("/thresholds")
def update_alert_thresholds(
    payload: AlertThresholdsUpdate,
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Update runtime operational alert thresholds (admin only)."""
    if payload.low_fuel_pct is not None:
        if not (5 <= payload.low_fuel_pct <= 80):
            raise HTTPException(status_code=400, detail="low_fuel_pct must be between 5 and 80")
        _alert_thresholds["low_fuel_pct"] = int(payload.low_fuel_pct)
    if payload.icu_critical_free_beds is not None:
        if not (0 <= payload.icu_critical_free_beds <= 20):
            raise HTTPException(status_code=400, detail="icu_critical_free_beds must be between 0 and 20")
        _alert_thresholds["icu_critical_free_beds"] = int(payload.icu_critical_free_beds)
    if payload.sla_risk_ratio is not None:
        if not (0.2 <= payload.sla_risk_ratio <= 0.99):
            raise HTTPException(status_code=400, detail="sla_risk_ratio must be in [0.2, 0.99]")
        _alert_thresholds["sla_risk_ratio"] = round(float(payload.sla_risk_ratio), 2)
    if payload.critical_urgency_min is not None:
        if not (5.0 <= payload.critical_urgency_min <= 10.0):
            raise HTTPException(status_code=400, detail="critical_urgency_min must be in [5.0, 10.0]")
        _alert_thresholds["critical_urgency_min"] = round(float(payload.critical_urgency_min), 2)
    return {"success": True, "updated_by": admin.username, "thresholds": dict(_alert_thresholds)}
