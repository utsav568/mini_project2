"""
roadsafety/backend/routers/drivers.py
=====================================
Driver roster, duty status, vehicle assignment, and performance endpoints
built on top of the Driver ORM model.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Dispatch, Driver, User, Vehicle
from ..security import record_audit, require_roles

router = APIRouter(prefix="/api/drivers", tags=["Drivers & Crew"])

ALLOWED_DUTY_STATUSES = ("Available", "Busy", "Off Duty")


class DriverCreate(BaseModel):
    user_id: int
    full_name: str
    badge_number: str
    phone: str
    assigned_vehicle_id: Optional[int] = None
    duty_status: Optional[str] = "Available"


def _serialize_driver(d: Driver) -> dict:
    return {
        "id": d.id,
        "user_id": d.user_id,
        "full_name": d.full_name,
        "badge_number": d.badge_number,
        "phone": d.phone,
        "assigned_vehicle_id": d.assigned_vehicle_id,
        "duty_status": d.duty_status,
        "current_lat": d.current_lat,
        "current_lon": d.current_lon,
        "last_gps_update": d.last_gps_update.isoformat() if d.last_gps_update else None,
    }


@router.get("")
def list_drivers(
    duty_status: Optional[str] = Query(None, description="Filter by duty status"),
    db: Session = Depends(get_db),
):
    """List registered emergency vehicle drivers with optional duty status filter."""
    query = db.query(Driver)
    if duty_status:
        query = query.filter(Driver.duty_status == duty_status.strip())
    drivers = query.order_by(Driver.id).all()
    return {"count": len(drivers), "drivers": [_serialize_driver(d) for d in drivers]}


@router.post("")
def register_driver(
    payload: DriverCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Register a driver profile linked to an existing user account."""
    target_user = db.query(User).filter(User.id == payload.user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="Linked user not found")
    if db.query(Driver).filter(Driver.user_id == payload.user_id).first():
        raise HTTPException(status_code=400, detail="Driver profile already exists for this user")
    duty = (payload.duty_status or "Available").strip()
    if duty not in ALLOWED_DUTY_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid duty_status '{duty}'. Must be one of {ALLOWED_DUTY_STATUSES}",
        )
    if payload.assigned_vehicle_id is not None:
        veh = db.query(Vehicle).filter(Vehicle.id == payload.assigned_vehicle_id).first()
        if not veh:
            raise HTTPException(status_code=404, detail="Assigned vehicle not found")

    driver = Driver(
        user_id=payload.user_id,
        full_name=payload.full_name.strip(),
        badge_number=payload.badge_number.strip(),
        phone=payload.phone.strip(),
        assigned_vehicle_id=payload.assigned_vehicle_id,
        duty_status=duty,
        last_gps_update=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(driver)
    record_audit(db, admin.username, admin.role, "REGISTER_DRIVER", driver.badge_number, driver.full_name)
    db.commit()
    db.refresh(driver)
    return _serialize_driver(driver)


class DriverDutyUpdate(BaseModel):
    duty_status: str


@router.patch("/{driver_id}/duty")
def update_driver_duty(
    driver_id: int,
    payload: DriverDutyUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "AMBULANCE_DRIVER", "admin"])),
):
    """Update driver duty status; prevents going Off Duty during an active dispatch."""
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    new_status = (payload.duty_status or "").strip()
    if new_status not in ALLOWED_DUTY_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid duty_status '{new_status}'. Must be one of {ALLOWED_DUTY_STATUSES}",
        )
    if new_status == "Off Duty":
        active = db.query(Dispatch).filter(
            Dispatch.driver_id == driver_id,
            Dispatch.status.in_(["Active", "Accepted", "En Route", "On Scene", "Transporting Patient", "At Hospital"]),
        ).first()
        if active:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot go Off Duty while assigned to active dispatch '{active.dispatch_id}'",
            )
    driver.duty_status = new_status
    record_audit(db, user.username, user.role, "DRIVER_DUTY_UPDATED", driver.badge_number, new_status)
    db.commit()
    db.refresh(driver)
    return {"success": True, "driver": _serialize_driver(driver)}


@router.get("/{driver_id}/stats")
def get_driver_stats(driver_id: int, db: Session = Depends(get_db)):
    """Return dispatch count, completed missions, and average response time for a driver."""
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")

    dispatches = db.query(Dispatch).filter(Dispatch.driver_id == driver_id).all()
    completed = sum(1 for d in dispatches if d.status == "Completed")
    rejected = sum(1 for d in dispatches if d.status == "Rejected")
    durations = [
        (d.on_scene_at - d.assigned_at).total_seconds() / 60.0
        for d in dispatches
        if d.assigned_at and d.on_scene_at and d.on_scene_at >= d.assigned_at
    ]
    avg_resp = round(sum(durations) / len(durations), 2) if durations else 0.0
    total_dist = round(sum(float(d.route_distance_km or 0.0) for d in dispatches), 2)

    return {
        "driver": _serialize_driver(driver),
        "total_dispatches": len(dispatches),
        "completed_dispatches": completed,
        "rejected_dispatches": rejected,
        "avg_response_time_min": avg_resp,
        "total_distance_km": total_dist,
    }


class DriverAssignVehicle(BaseModel):
    vehicle_id: int


@router.post("/{driver_id}/assign-vehicle")
def assign_vehicle_to_driver(
    driver_id: int,
    payload: DriverAssignVehicle,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Assign an emergency vehicle to a driver."""
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    veh = db.query(Vehicle).filter(Vehicle.id == payload.vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    driver.assigned_vehicle_id = veh.id
    veh.active_driver_id = driver.user_id
    record_audit(db, admin.username, admin.role, "ASSIGN_DRIVER_VEHICLE", driver.badge_number, veh.callsign)
    db.commit()
    db.refresh(driver)
    return {"success": True, "driver": _serialize_driver(driver), "vehicle_callsign": veh.callsign}


@router.post("/{driver_id}/unassign-vehicle")
def unassign_vehicle_from_driver(
    driver_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Unassign a driver from their currently linked vehicle."""
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    if driver.assigned_vehicle_id:
        veh = db.query(Vehicle).filter(Vehicle.id == driver.assigned_vehicle_id).first()
        if veh and veh.active_driver_id == driver.user_id:
            veh.active_driver_id = None
    driver.assigned_vehicle_id = None
    record_audit(db, admin.username, admin.role, "UNASSIGN_DRIVER_VEHICLE", driver.badge_number, "cleared")
    db.commit()
    db.refresh(driver)
    return {"success": True, "driver": _serialize_driver(driver)}


@router.get("/{driver_id}/stats")
def get_driver_stats(driver_id: int, db: Session = Depends(get_db)):
    """Return dispatch count, completed missions, and average response time for a driver."""
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")

    dispatches = db.query(Dispatch).filter(Dispatch.driver_id == driver_id).all()
    completed = sum(1 for d in dispatches if d.status == "Completed")
    rejected = sum(1 for d in dispatches if d.status == "Rejected")
    durations = [
        (d.on_scene_at - d.assigned_at).total_seconds() / 60.0
        for d in dispatches
        if d.assigned_at and d.on_scene_at and d.on_scene_at >= d.assigned_at
    ]
    avg_resp = round(sum(durations) / len(durations), 2) if durations else 0.0
    total_dist = round(sum(float(d.route_distance_km or 0.0) for d in dispatches), 2)

    return {
        "driver": _serialize_driver(driver),
        "total_dispatches": len(dispatches),
        "completed_dispatches": completed,
        "rejected_dispatches": rejected,
        "avg_response_time_min": avg_resp,
        "total_distance_km": total_dist,
    }
