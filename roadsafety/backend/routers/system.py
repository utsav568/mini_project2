"""
roadsafety/backend/routers/system.py
====================================
System liveness/readiness probes, database table diagnostics, runtime metadata,
and configurable alert threshold settings.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database import engine, get_db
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
