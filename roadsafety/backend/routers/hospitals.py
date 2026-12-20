"""
roadsafety/backend/routers/hospitals.py
=======================================
Hospital directory, live ICU bed allocation, incoming ambulance telemetry,
bed reservation approvals, and patient handover workflows.
"""

import math
import secrets
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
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
ALLOWED_BED_TYPES = ("ICU", "Trauma", "General", "Emergency")
FINALIZED_HANDOVER_STATUSES = ("Rejected", "Released", "Transferred")


class HospitalBedItemCreate(BaseModel):
    bed_number: str
    bed_type: str = "ICU"
    is_occupied: bool = False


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


@router.get("/reservations/search")
def search_bed_reservations(
    status: Optional[str] = Query(None),
    bed_type: Optional[str] = Query(None),
    incident_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Search bed reservations across all hospitals with optional filters."""
    query = db.query(BedReservation)
    if status:
        query = query.filter(BedReservation.status == status.strip())
    if bed_type:
        query = query.filter(BedReservation.bed_type == bed_type.strip())
    if incident_id:
        query = query.filter(BedReservation.incident_id == incident_id.strip())
    items = query.order_by(BedReservation.reserved_at.desc()).limit(limit).all()
    return {
        "count": len(items),
        "reservations": [
            {
                "reservation_id": r.reservation_id,
                "hospital_id": r.hospital_id,
                "incident_id": r.incident_id,
                "patient_identifier": r.patient_identifier,
                "bed_type": r.bed_type,
                "status": r.status,
                "patient_handover_status": r.patient_handover_status,
                "reserved_at": r.reserved_at.isoformat() if r.reserved_at else None,
            }
            for r in items
        ],
    }


@router.get("/alerts")
def get_hospital_alerts(
    low_icu_threshold: int = Query(2, ge=0, le=20),
    db: Session = Depends(get_db),
):
    """List hospitals on Diversion, Surge Capacity, or critically low ICU bed stock."""
    alerts = []
    for h in db.query(Hospital).all():
        reasons = []
        if h.status == "Diversion":
            reasons.append("Diversion")
        elif h.status == "Surge Capacity":
            reasons.append("Surge Capacity")
        if int(h.available_icu_beds or 0) <= low_icu_threshold:
            reasons.append("Low ICU Beds")
        if reasons:
            alerts.append({
                "hospital_id": h.id,
                "name": h.name,
                "status": h.status,
                "available_icu_beds": h.available_icu_beds,
                "total_icu_beds": h.total_icu_beds,
                "reasons": reasons,
            })
    return {"low_icu_threshold": low_icu_threshold, "count": len(alerts), "alerts": alerts}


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


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@router.get("/recommend")
def recommend_hospitals(
    latitude: float = Query(..., description="Patient/incident latitude"),
    longitude: float = Query(..., description="Patient/incident longitude"),
    bed_type: str = Query("ICU", description="Required bed type: ICU or General"),
    limit: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """Recommend non-diversion hospitals ranked by distance, ETA, and available bed capacity."""
    if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Invalid GPS coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )
    norm_type = (bed_type or "ICU").strip().upper()
    if norm_type not in ("ICU", "GENERAL"):
        raise HTTPException(status_code=400, detail="bed_type must be 'ICU' or 'General'")

    results = []
    for h in db.query(Hospital).all():
        if h.status == "Diversion":
            continue
        avail = int(h.available_icu_beds if norm_type == "ICU" else h.available_general_beds)
        if avail <= 0:
            continue
        dist_km = round(_haversine_km(latitude, longitude, h.latitude, h.longitude), 2)
        eta_min = round(max(1.0, (dist_km * 1.3 / 40.0) * 60.0), 1)
        # Prefer shorter distance with bonus for Surge-free operational status and higher capacity
        surge_penalty = 2.0 if h.status == "Surge Capacity" else 0.0
        score = round(eta_min + surge_penalty - min(avail, 10) * 0.2, 2)
        results.append({
            "hospital_id": h.id,
            "name": h.name,
            "category": h.category,
            "status": h.status,
            "bed_type": "ICU" if norm_type == "ICU" else "General",
            "available_beds": avail,
            "distance_km": dist_km,
            "estimated_eta_min": eta_min,
            "score": score,
            "emergency_hotline": h.emergency_hotline,
        })

    results.sort(key=lambda item: item["score"])
    return {
        "target": {"latitude": latitude, "longitude": longitude},
        "bed_type": "ICU" if norm_type == "ICU" else "General",
        "count": len(results[:limit]),
        "recommendations": results[:limit],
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


@router.get("/{hospital_id}/bed-inventory")
def get_bed_inventory(
    hospital_id: int,
    bed_type: Optional[str] = Query(None),
    available_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """List individual room/bay beds for a hospital."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    query = db.query(HospitalBed).filter(HospitalBed.hospital_id == hospital_id)
    if bed_type:
        query = query.filter(HospitalBed.bed_type == bed_type.strip())
    if available_only:
        query = query.filter(HospitalBed.is_occupied == False)  # noqa: E712
    beds = query.order_by(HospitalBed.bed_type, HospitalBed.bed_number).all()
    return {
        "hospital_id": hospital_id,
        "count": len(beds),
        "beds": [
            {
                "id": b.id,
                "bed_number": b.bed_number,
                "bed_type": b.bed_type,
                "is_occupied": bool(b.is_occupied),
                "current_reservation_id": b.current_reservation_id,
                "last_updated": b.last_updated.isoformat() if b.last_updated else None,
            }
            for b in beds
        ],
    }


@router.post("/{hospital_id}/bed-inventory")
def add_bed_to_inventory(
    hospital_id: int,
    payload: HospitalBedItemCreate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user),
):
    """Register an individual bed/bay in a hospital's tracked inventory."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    bed_num = (payload.bed_number or "").strip()
    if not bed_num:
        raise HTTPException(status_code=400, detail="bed_number is required")
    if payload.bed_type not in ALLOWED_BED_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid bed_type '{payload.bed_type}'. Must be one of {ALLOWED_BED_TYPES}",
        )
    exists = db.query(HospitalBed).filter(
        HospitalBed.hospital_id == hospital_id,
        HospitalBed.bed_number == bed_num,
    ).first()
    if exists:
        raise HTTPException(status_code=400, detail=f"Bed '{bed_num}' already exists at {hosp.name}")

    bed = HospitalBed(
        hospital_id=hospital_id,
        bed_number=bed_num,
        bed_type=payload.bed_type,
        is_occupied=bool(payload.is_occupied),
    )
    db.add(bed)
    record_audit(db, user.username, user.role, "ADD_HOSPITAL_BED", hosp.name, f"{bed.bed_type} {bed.bed_number}")
    db.commit()
    db.refresh(bed)
    return {
        "success": True,
        "id": bed.id,
        "hospital_id": hospital_id,
        "bed_number": bed.bed_number,
        "bed_type": bed.bed_type,
        "is_occupied": bool(bed.is_occupied),
    }


class HospitalBloodBankUpdate(BaseModel):
    blood_bank_status: str


@router.patch("/{hospital_id}/blood-bank")
async def update_blood_bank_status(
    hospital_id: int,
    payload: HospitalBloodBankUpdate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user),
):
    """Update a hospital's live blood bank inventory status and broadcast to ecosystem."""
    hosp = db.query(Hospital).filter(Hospital.id == hospital_id).first()
    if not hosp:
        raise HTTPException(status_code=404, detail="Hospital not found")
    status_text = (payload.blood_bank_status or "").strip()
    if not status_text:
        raise HTTPException(status_code=400, detail="blood_bank_status cannot be empty")
    if len(status_text) > 256:
        raise HTTPException(status_code=400, detail="blood_bank_status exceeds 256 characters")

    hosp.blood_bank_status = status_text
    record_audit(db, user.username, user.role, "UPDATE_BLOOD_BANK", hosp.name, status_text)
    db.commit()
    db.refresh(hosp)

    await ws_manager.broadcast("HOSPITAL_BLOOD_BANK_UPDATED", {
        "hospital_id": hosp.id,
        "name": hosp.name,
        "blood_bank_status": hosp.blood_bank_status,
        "updated_by": user.username,
    })
    return {
        "success": True,
        "hospital_id": hosp.id,
        "name": hosp.name,
        "blood_bank_status": hosp.blood_bank_status,
    }


class HospitalBedToggle(BaseModel):
    is_occupied: bool
    current_reservation_id: Optional[str] = None


@router.patch("/{hospital_id}/bed-inventory/{bed_id}")
def update_bed_occupancy(
    hospital_id: int,
    bed_id: int,
    payload: HospitalBedToggle,
    db: Session = Depends(get_db),
    user = Depends(get_current_user),
):
    """Toggle occupied state for an individual tracked hospital bed."""
    bed = db.query(HospitalBed).filter(
        HospitalBed.id == bed_id,
        HospitalBed.hospital_id == hospital_id,
    ).first()
    if not bed:
        raise HTTPException(status_code=404, detail="Tracked hospital bed not found")
    bed.is_occupied = bool(payload.is_occupied)
    bed.current_reservation_id = payload.current_reservation_id if bed.is_occupied else None
    record_audit(
        db, user.username, user.role, "UPDATE_BED_STATE", f"H{hospital_id}:{bed.bed_number}",
        f"occupied={bed.is_occupied}"
    )
    db.commit()
    db.refresh(bed)
    return {
        "success": True,
        "id": bed.id,
        "hospital_id": hospital_id,
        "bed_number": bed.bed_number,
        "is_occupied": bool(bed.is_occupied),
        "current_reservation_id": bed.current_reservation_id,
    }


@router.get("/{hospital_id}/reservations")
def get_hospital_reservations(hospital_id: int, db: Session = Depends(get_db)):
    """Retrieve all active bed reservations for this hospital."""
    return db.query(BedReservation).filter(
        BedReservation.hospital_id == hospital_id
    ).order_by(BedReservation.reserved_at.desc()).limit(50).all()
