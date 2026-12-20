"""
roadsafety/backend/routers/hospitals.py
=======================================
Hospital directory, live ICU bed allocation, incoming ambulance telemetry,
bed reservation approvals, and patient handover workflows.
"""

import secrets
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from pydantic import BaseModel

from ..database import get_db
from ..models import Hospital, HospitalBed, BedReservation, PatientHandoff, Dispatch, Incident
from ..schemas import (
    HospitalResponse, BedReservationCreate, BedReservationResponse,
    BedReservationAction, PatientHandoverCreate
)
from ..security import get_current_user, require_roles, record_audit
from ..websocket_manager import ws_manager

router = APIRouter(prefix="/api/hospitals", tags=["Hospitals & Emergency Beds"])


ALLOWED_HOSPITAL_STATUSES = ("Operational", "Surge Capacity", "Diversion")
FINALIZED_HANDOVER_STATUSES = ("Rejected", "Released", "Transferred")


def generate_reservation_id(db: Optional[Session] = None) -> str:
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    for _ in range(20):
        rand_code = secrets.randbelow(90000) + 10000
        candidate = f"RES-{today}-{rand_code}"
        if db is None or not db.query(BedReservation).filter(BedReservation.reservation_id == candidate).first():
            return candidate
    return f"RES-{today}-{uuid.uuid4().hex[:6].upper()}"


class HospitalBedUpdate(BaseModel):
    available_icu_beds: Optional[int] = None
    available_general_beds: Optional[int] = None
    status: Optional[str] = None  # Operational, Surge Capacity, Diversion


@router.get("", response_model=List[HospitalResponse])
def get_hospitals(db: Session = Depends(get_db)):
    """Retrieve all regional trauma hospitals with live bed capacity."""
    return db.query(Hospital).order_by(Hospital.category, Hospital.name).all()


@router.get("/summary")
def get_hospitals_summary(db: Session = Depends(get_db)):
    """Return aggregated regional trauma center capacity and operational status counts."""
    hospitals_list = db.query(Hospital).all()
    total_icu = sum(h.total_icu_beds or 0 for h in hospitals_list)
    avail_icu = sum(h.available_icu_beds or 0 for h in hospitals_list)
    total_gen = sum(h.total_general_beds or 0 for h in hospitals_list)
    avail_gen = sum(h.available_general_beds or 0 for h in hospitals_list)

    by_status = {"Operational": 0, "Surge Capacity": 0, "Diversion": 0}
    for h in hospitals_list:
        by_status[h.status] = by_status.get(h.status, 0) + 1

    icu_occ_pct = round(((total_icu - avail_icu) / total_icu) * 100.0, 1) if total_icu else 0.0
    gen_occ_pct = round(((total_gen - avail_gen) / total_gen) * 100.0, 1) if total_gen else 0.0

    return {
        "total_hospitals": len(hospitals_list),
        "by_status": by_status,
        "icu": {
            "total": total_icu,
            "available": avail_icu,
            "occupied": max(0, total_icu - avail_icu),
            "occupancy_pct": icu_occ_pct,
        },
        "general": {
            "total": total_gen,
            "available": avail_gen,
            "occupied": max(0, total_gen - avail_gen),
            "occupancy_pct": gen_occ_pct,
        },
    }


@router.get("/{hospital_id}", response_model=HospitalResponse)
def get_hospital(hospital_id: int, db: Session = Depends(get_db)):
    """Retrieve single hospital details."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    return hosp


@router.patch("/{hospital_id}/beds")
async def update_hospital_beds(
    hospital_id: int,
    payload: HospitalBedUpdate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """Hospital operator updates live ICU bed availability and operational status."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")

    if payload.available_icu_beds is not None:
        hosp.available_icu_beds = max(0, min(hosp.total_icu_beds, payload.available_icu_beds))
    if payload.available_general_beds is not None:
        hosp.available_general_beds = max(0, min(hosp.total_general_beds, payload.available_general_beds))
    if payload.status:
        if payload.status not in ALLOWED_HOSPITAL_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid hospital status '{payload.status}'. Must be one of {ALLOWED_HOSPITAL_STATUSES}"
            )
        hosp.status = payload.status

    record_audit(db, user.username, user.role, "UPDATE_HOSPITAL_BEDS", hosp.name, f"ICU: {hosp.available_icu_beds}")
    db.commit()

    await ws_manager.broadcast("HOSPITAL_CAPACITY_UPDATED", {
        "hospital_id": hosp.id,
        "name": hosp.name,
        "available_icu_beds": hosp.available_icu_beds,
        "available_general_beds": hosp.available_general_beds,
        "status": hosp.status,
    })

    return {"success": True, "hospital": hosp}


@router.post("/reserve", response_model=BedReservationResponse)
async def reserve_bed(
    payload: BedReservationCreate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """
    Transactionally reserve a trauma/ICU bed.
    Prevents negative bed counts and double booking.
    """
    hosp = db.query(Hospital).filter(Hospital.id == payload.hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")

    if hosp.status == "Diversion":
        raise HTTPException(status_code=400, detail=f"Cannot reserve bed at {hosp.name}: Facility on Diversion")

    if hosp.available_icu_beds <= 0:
        raise HTTPException(status_code=400, detail=f"Zero ICU beds available at {hosp.name} (0/{hosp.total_icu_beds})")

    # Check for duplicate active reservation for same patient
    existing = db.query(BedReservation).filter(
        BedReservation.hospital_id == payload.hospital_id,
        BedReservation.incident_id == payload.incident_id,
        BedReservation.patient_identifier == payload.patient_identifier,
        BedReservation.patient_handover_status == "Pending Arrival"
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Active reservation already exists ({existing.reservation_id})")

    res_id = generate_reservation_id(db)
    reservation = BedReservation(
        reservation_id=res_id,
        hospital_id=hosp.id,
        incident_id=payload.incident_id,
        dispatch_id=payload.dispatch_id,
        patient_identifier=payload.patient_identifier,
        bed_type=payload.bed_type or "ICU",
        reserved_by=user.username,
        patient_handover_status="Pending Arrival",
        status="Pending",
        notes=payload.notes,
    )
    db.add(reservation)

    # Safely decrement available bed count
    hosp.available_icu_beds = max(0, hosp.available_icu_beds - 1)

    record_audit(db, user.username, user.role, "RESERVE_BED", res_id, f"Reserved ICU bed at {hosp.name}")
    db.commit()
    db.refresh(reservation)

    await ws_manager.broadcast("BED_RESERVED", {
        "reservation_id": reservation.reservation_id,
        "hospital_id": hosp.id,
        "hospital_name": hosp.name,
        "incident_id": payload.incident_id,
        "patient_identifier": payload.patient_identifier,
        "available_icu_beds": hosp.available_icu_beds,
    })

    return reservation


@router.post("/reservation/{reservation_id}/action")
async def handle_reservation_action(
    reservation_id: str,
    payload: BedReservationAction,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """
    Hospital action on bed reservation:
    - accept: Accepted
    - reject: Rejected (releases reserved bed back to hospital count)
    - admit: Patient Admitted
    - release: Released (restores bed count)
    """
    res = db.query(BedReservation).filter(BedReservation.reservation_id == reservation_id).first()
    if not res:
        raise HTTPException(status_code=404, detail="Reservation not found")

    hosp = db.query(Hospital).filter(Hospital.id == res.hospital_id).first()
    action = payload.action.lower()

    if action == "accept":
        if res.status in ("Rejected", "Completed") or res.patient_handover_status in FINALIZED_HANDOVER_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot accept reservation in state status='{res.status}', handover='{res.patient_handover_status}'"
            )
        res.status = "Accepted"
    elif action == "reject":
        if res.status == "Rejected" or res.patient_handover_status in FINALIZED_HANDOVER_STATUSES:
            raise HTTPException(status_code=400, detail="Reservation has already been rejected or released")
        if res.patient_handover_status == "Patient Admitted":
            raise HTTPException(status_code=400, detail="Cannot reject a reservation after patient admission")
        res.status = "Rejected"
        res.patient_handover_status = "Rejected"
        res.rejection_reason = payload.reason or "Hospital at critical capacity"
        # Restore reserved bed once
        if hosp:
            hosp.available_icu_beds = min(hosp.total_icu_beds, hosp.available_icu_beds + 1)
    elif action == "admit":
        if res.status == "Rejected" or res.patient_handover_status in FINALIZED_HANDOVER_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot admit patient for reservation in handover state '{res.patient_handover_status}'"
            )
        res.patient_handover_status = "Patient Admitted"
        res.status = "Completed"
        res.handover_at = datetime.now(timezone.utc).replace(tzinfo=None)
    elif action in ("release", "transfer"):
        if res.patient_handover_status in FINALIZED_HANDOVER_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Bed reservation already finalized as '{res.patient_handover_status}'"
            )
        res.patient_handover_status = "Released" if action == "release" else "Transferred"
        res.status = "Completed"
        if hosp:
            hosp.available_icu_beds = min(hosp.total_icu_beds, hosp.available_icu_beds + 1)
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {payload.action}")

    record_audit(db, user.username, user.role, "RESERVATION_ACTION", res.reservation_id, f"Action: {action}")
    db.commit()

    await ws_manager.broadcast("RESERVATION_UPDATED", {
        "reservation_id": res.reservation_id,
        "action": action,
        "status": res.status,
        "patient_handover_status": res.patient_handover_status,
        "hospital_id": hosp.id if hosp else None,
        "available_icu_beds": hosp.available_icu_beds if hosp else None,
    })

    return {
        "success": True,
        "reservation_id": res.reservation_id,
        "action": action,
        "status": res.status,
    }


@router.get("/{hospital_id}/incoming")
def get_incoming_ambulances(hospital_id: int, db: Session = Depends(get_db)):
    """Retrieve all incoming dispatches currently transporting patients to this hospital."""
    incoming = db.query(Dispatch).filter(
        Dispatch.destination_hospital_id == hospital_id,
        Dispatch.status.in_(["En Route", "On Scene", "Transporting Patient", "At Hospital"])
    ).all()

    results = []
    for d in incoming:
        inc = db.query(Incident).filter(Incident.incident_id == d.incident_id).first()
        results.append({
            "dispatch": d,
            "incident": inc,
        })
    return results


@router.post("/handoffs")
async def record_patient_handoff(
    payload: PatientHandoverCreate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user),
):
    """Record clinical handover of a patient from ambulance crew to receiving doctor."""
    res = db.query(BedReservation).filter(
        BedReservation.reservation_id == payload.reservation_id
    ).first()
    if not res:
        raise HTTPException(status_code=404, detail="Bed reservation not found")
    if res.status == "Rejected" or res.patient_handover_status in FINALIZED_HANDOVER_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot record handoff for reservation in state '{res.patient_handover_status}'",
        )
    if not (payload.receiving_doctor or "").strip():
        raise HTTPException(status_code=400, detail="receiving_doctor is required")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    handoff = PatientHandoff(
        reservation_id=res.reservation_id,
        incident_id=res.incident_id,
        hospital_id=res.hospital_id,
        patient_condition=(payload.patient_condition or "Critical Stabilized").strip(),
        receiving_doctor=payload.receiving_doctor.strip(),
        handover_notes=(payload.handover_notes or "").strip(),
        completed_at=now,
    )
    db.add(handoff)

    res.patient_handover_status = "Patient Admitted"
    res.status = "Completed"
    res.handover_at = now

    record_audit(
        db, user.username, user.role, "PATIENT_HANDOFF", res.reservation_id,
        f"Doctor: {handoff.receiving_doctor}; Condition: {handoff.patient_condition}"
    )
    db.commit()
    db.refresh(handoff)

    await ws_manager.broadcast("PATIENT_HANDOFF_RECORDED", {
        "handoff_id": handoff.id,
        "reservation_id": handoff.reservation_id,
        "hospital_id": handoff.hospital_id,
        "incident_id": handoff.incident_id,
        "receiving_doctor": handoff.receiving_doctor,
        "patient_condition": handoff.patient_condition,
    })
    return {
        "success": True,
        "handoff_id": handoff.id,
        "reservation_id": handoff.reservation_id,
        "hospital_id": handoff.hospital_id,
        "incident_id": handoff.incident_id,
        "patient_condition": handoff.patient_condition,
        "receiving_doctor": handoff.receiving_doctor,
        "handover_notes": handoff.handover_notes,
        "completed_at": handoff.completed_at.isoformat() if handoff.completed_at else None,
    }


@router.get("/{hospital_id}/handoffs")
def list_hospital_handoffs(hospital_id: int, db: Session = Depends(get_db)):
    """List recent patient handoffs recorded at a hospital."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    records = (
        db.query(PatientHandoff)
        .filter(PatientHandoff.hospital_id == hospital_id)
        .order_by(PatientHandoff.completed_at.desc(), PatientHandoff.id.desc())
        .limit(50)
        .all()
    )
    return {
        "hospital_id": hospital_id,
        "count": len(records),
        "handoffs": [
            {
                "id": h.id,
                "reservation_id": h.reservation_id,
                "incident_id": h.incident_id,
                "patient_condition": h.patient_condition,
                "receiving_doctor": h.receiving_doctor,
                "handover_notes": h.handover_notes,
                "completed_at": h.completed_at.isoformat() if h.completed_at else None,
            }
            for h in records
        ],
    }


@router.get("/{hospital_id}/reservations")
def get_hospital_reservations(hospital_id: int, db: Session = Depends(get_db)):
    """Retrieve all active bed reservations for this hospital."""
    return db.query(BedReservation).filter(
        BedReservation.hospital_id == hospital_id
    ).order_by(BedReservation.reserved_at.desc()).limit(50).all()
