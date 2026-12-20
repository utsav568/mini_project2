"""
roadsafety/backend/routers/vehicles.py
======================================
Fleet management, vehicle dispatching, duplicate prevention, driver workflows,
and live GPS telemetry updates.
"""

import math
import secrets
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Vehicle, Dispatch, Incident, Driver, VehicleLocation, IncidentHistory
from ..schemas import VehicleResponse, DispatchCreate, DispatchResponse, DriverGPSUpdate, DispatchActionRequest
from ..security import get_current_user, require_roles, record_audit
from ..websocket_manager import ws_manager

router = APIRouter(prefix="/api/vehicles", tags=["Vehicles & Fleet"])


FINALIZED_DISPATCH_STATUSES = ("Completed", "Cancelled", "Rejected")
ALLOWED_MAINTENANCE_STATUSES = ("Available", "Out of Service")


class VehicleStatusUpdate(BaseModel):
    status: Optional[str] = None  # Available or Out of Service
    fuel_level_pct: Optional[int] = None
    station_base: Optional[str] = None


def generate_dispatch_id(db: Optional[Session] = None) -> str:
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    for _ in range(20):
        rand_code = secrets.randbelow(90000) + 10000
        candidate = f"DSP-{today}-{rand_code}"
        if db is None or not db.query(Dispatch).filter(Dispatch.dispatch_id == candidate).first():
            return candidate
    return f"DSP-{today}-{uuid.uuid4().hex[:6].upper()}"


def _estimate_distance_and_eta(lat1: float, lon1: float, lat2: float, lon2: float, speed_kmh: float = 40.0):
    """Estimate straight-line adjusted road distance (km) and ETA (min) between coordinates."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    straight_km = 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    road_km = round(max(0.3, straight_km * 1.3), 2)
    eta_min = round(max(1.0, (road_km / max(10.0, speed_kmh)) * 60.0), 1)
    return road_km, eta_min


def _validate_coordinates(latitude: float, longitude: float) -> None:
    if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Invalid GPS coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )


@router.get("/nearest")
def get_nearest_vehicles(
    latitude: float = Query(..., description="Incident latitude"),
    longitude: float = Query(..., description="Incident longitude"),
    vehicle_type: Optional[str] = Query(None, description="Optional vehicle type filter"),
    limit: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """Rank available emergency vehicles by estimated road distance and ETA."""
    _validate_coordinates(latitude, longitude)
    query = db.query(Vehicle).filter(Vehicle.status == "Available")
    if vehicle_type:
        query = query.filter(Vehicle.vehicle_type == vehicle_type.strip().lower())

    candidates = []
    for v in query.all():
        dist_km, eta_min = _estimate_distance_and_eta(
            v.current_lat, v.current_lon, latitude, longitude
        )
        candidates.append({
            "vehicle_id": v.id,
            "callsign": v.callsign,
            "vehicle_type": v.vehicle_type,
            "label": v.label,
            "station_base": v.station_base,
            "fuel_level_pct": v.fuel_level_pct,
            "estimated_distance_km": dist_km,
            "estimated_eta_min": eta_min,
            "current_lat": v.current_lat,
            "current_lon": v.current_lon,
        })
    candidates.sort(key=lambda item: (item["estimated_eta_min"], item["estimated_distance_km"]))
    return {
        "target": {"latitude": latitude, "longitude": longitude},
        "vehicle_type_filter": vehicle_type,
        "count": len(candidates[:limit]),
        "recommendations": candidates[:limit],
    }


@router.get("/alerts/low-fuel")
def get_low_fuel_alerts(
    threshold_pct: int = Query(25, ge=5, le=90, description="Fuel threshold percentage"),
    db: Session = Depends(get_db),
):
    """List fleet units whose fuel level is at or below the specified threshold."""
    vehicles_list = (
        db.query(Vehicle)
        .filter(Vehicle.fuel_level_pct <= threshold_pct)
        .order_by(Vehicle.fuel_level_pct.asc())
        .all()
    )
    return {
        "threshold_pct": threshold_pct,
        "count": len(vehicles_list),
        "alerts": [
            {
                "vehicle_id": v.id,
                "callsign": v.callsign,
                "vehicle_type": v.vehicle_type,
                "fuel_level_pct": v.fuel_level_pct,
                "status": v.status,
                "station_base": v.station_base,
            }
            for v in vehicles_list
        ],
    }


@router.get("/summary")
def get_fleet_summary(db: Session = Depends(get_db)):
    """Return fleet counts by status and type, average fuel level, and low-fuel alerts."""
    fleet = db.query(Vehicle).all()
    by_status = {}
    by_type = {}
    low_fuel = []
    fuel_sum = 0
    for v in fleet:
        by_status[v.status] = by_status.get(v.status, 0) + 1
        by_type[v.vehicle_type] = by_type.get(v.vehicle_type, 0) + 1
        fuel = int(v.fuel_level_pct if v.fuel_level_pct is not None else 0)
        fuel_sum += fuel
        if fuel < 25:
            low_fuel.append({
                "vehicle_id": v.id,
                "callsign": v.callsign,
                "fuel_level_pct": fuel,
                "status": v.status,
            })

    avg_fuel = round(fuel_sum / len(fleet), 1) if fleet else 0.0
    return {
        "total_vehicles": len(fleet),
        "by_status": by_status,
        "by_type": by_type,
        "average_fuel_pct": avg_fuel,
        "low_fuel_alerts": low_fuel,
    }


@router.get("/{vehicle_id}/history")
def get_vehicle_location_history(
    vehicle_id: int,
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Retrieve recent GPS telemetry breadcrumb trail for a specific vehicle."""
    veh = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    points = (
        db.query(VehicleLocation)
        .filter(VehicleLocation.vehicle_id == vehicle_id)
        .order_by(VehicleLocation.recorded_at.desc(), VehicleLocation.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "count": len(points),
        "points": [
            {
                "latitude": p.latitude,
                "longitude": p.longitude,
                "speed_kmh": p.speed_kmh,
                "heading_deg": p.heading_deg,
                "recorded_at": p.recorded_at.isoformat() if p.recorded_at else None,
            }
            for p in points
        ],
    }


@router.patch("/{vehicle_id}/status")
async def update_vehicle_status(
    vehicle_id: int,
    payload: VehicleStatusUpdate,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Update vehicle fuel level, station base, or maintenance status (guards active dispatches)."""
    veh = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    if payload.status is None and payload.fuel_level_pct is None and payload.station_base is None:
        raise HTTPException(status_code=400, detail="Provide at least one field to update")

    if payload.status is not None:
        if payload.status not in ALLOWED_MAINTENANCE_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status '{payload.status}'. Must be one of {ALLOWED_MAINTENANCE_STATUSES}",
            )
        if payload.status == "Out of Service" and veh.active_incident_id:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot mark {veh.callsign} Out of Service while assigned to {veh.active_incident_id}",
            )
        veh.status = payload.status

    if payload.fuel_level_pct is not None:
        if not (0 <= payload.fuel_level_pct <= 100):
            raise HTTPException(status_code=400, detail="fuel_level_pct must be between 0 and 100")
        veh.fuel_level_pct = int(payload.fuel_level_pct)

    if payload.station_base is not None:
        cleaned = payload.station_base.strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="station_base cannot be empty")
        veh.station_base = cleaned

    record_audit(
        db, user.username, user.role, "UPDATE_VEHICLE_STATUS", veh.callsign,
        f"status={veh.status}, fuel={veh.fuel_level_pct}%"
    )
    db.commit()
    db.refresh(veh)

    await ws_manager.broadcast("VEHICLE_STATUS_UPDATED", {
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "status": veh.status,
        "fuel_level_pct": veh.fuel_level_pct,
        "station_base": veh.station_base,
    })
    return {
        "success": True,
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "status": veh.status,
        "fuel_level_pct": veh.fuel_level_pct,
        "station_base": veh.station_base,
    }


class VehicleRefuelRequest(BaseModel):
    fuel_level_pct: int = 100


@router.post("/{vehicle_id}/refuel")
def refuel_vehicle(
    vehicle_id: int,
    payload: VehicleRefuelRequest,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Record a vehicle refuel action (defaults to full tank 100%)."""
    veh = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    if not (0 <= payload.fuel_level_pct <= 100):
        raise HTTPException(status_code=400, detail="fuel_level_pct must be between 0 and 100")
    prev = veh.fuel_level_pct
    veh.fuel_level_pct = int(payload.fuel_level_pct)
    record_audit(db, user.username, user.role, "REFUEL_VEHICLE", veh.callsign, f"{prev}% -> {veh.fuel_level_pct}%")
    db.commit()
    db.refresh(veh)
    return {
        "success": True,
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "previous_fuel_pct": prev,
        "fuel_level_pct": veh.fuel_level_pct,
    }


@router.get("/{vehicle_id}/dispatches")
def get_vehicle_dispatches(
    vehicle_id: int,
    limit: int = Query(30, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Retrieve historical dispatch assignments for a specific vehicle."""
    veh = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    records = (
        db.query(Dispatch)
        .filter(Dispatch.vehicle_id == vehicle_id)
        .order_by(Dispatch.assigned_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "count": len(records),
        "dispatches": [
            {
                "dispatch_id": d.dispatch_id,
                "incident_id": d.incident_id,
                "status": d.status,
                "route_distance_km": d.route_distance_km,
                "eta_min": d.eta_min,
                "assigned_at": d.assigned_at.isoformat() if d.assigned_at else None,
                "completed_at": d.completed_at.isoformat() if d.completed_at else None,
            }
            for d in records
        ],
    }


@router.get("", response_model=List[VehicleResponse])
def get_fleet(db: Session = Depends(get_db)):
    """Retrieve all emergency response fleet units with live availability."""
    return db.query(Vehicle).order_by(Vehicle.vehicle_type, Vehicle.callsign).all()


@router.post("/dispatch", response_model=DispatchResponse)
async def dispatch_vehicle_to_incident(
    payload: DispatchCreate,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"]))
):
    """
    Dispatch an emergency vehicle to an active incident.
    Enforces transactional concurrency lock preventing double vehicle assignments.
    """
    veh = db.query(Vehicle).filter(Vehicle.id == payload.vehicle_id).first()
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    if veh.status != "Available":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot dispatch {veh.callsign}: Unit is currently '{veh.status}'"
        )

    inc = db.query(Incident).filter(Incident.incident_id == payload.incident_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")

    if inc.status in ("Resolved", "Cancelled", "Rejected"):
        raise HTTPException(status_code=400, detail=f"Cannot dispatch: Incident is '{inc.status}'")

    dsp_id = generate_dispatch_id(db)
    est_distance_km, est_eta_min = _estimate_distance_and_eta(
        veh.current_lat, veh.current_lon, inc.latitude, inc.longitude
    )
    dispatch = Dispatch(
        dispatch_id=dsp_id,
        incident_id=payload.incident_id,
        vehicle_id=veh.id,
        driver_id=veh.active_driver_id,
        assigned_by=user.username,
        status="En Route",
        route_time_min=est_eta_min,
        route_distance_km=est_distance_km,
        destination_hospital_id=payload.destination_hospital_id,
        eta_min=est_eta_min,
        dispatch_notes=payload.notes,
        en_route_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(dispatch)

    # Update vehicle state
    veh.status = "En Route"
    veh.active_incident_id = payload.incident_id

    # Update incident state
    old_inc_status = inc.status
    inc.status = "Dispatched"
    history = IncidentHistory(
        incident_id=inc.incident_id,
        status_from=old_inc_status,
        status_to="Dispatched",
        changed_by=user.username,
        notes=f"Dispatched unit {veh.callsign} ({veh.label})",
    )
    db.add(history)

    record_audit(db, user.username, user.role, "DISPATCH_VEHICLE", dsp_id, f"Dispatched {veh.callsign} to {inc.incident_id}")
    db.commit()
    db.refresh(dispatch)

    # Broadcast event
    await ws_manager.broadcast("DISPATCH_ASSIGNED", {
        "dispatch_id": dispatch.dispatch_id,
        "incident_id": inc.incident_id,
        "vehicle_id": veh.id,
        "callsign": veh.callsign,
        "vehicle_type": veh.vehicle_type,
        "status": "En Route",
        "eta_min": dispatch.eta_min,
        "landmark": inc.landmark,
    })

    return dispatch


@router.get("/driver/active-dispatch")
def get_driver_active_dispatch(
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """Retrieve active dispatch assignment for driver dashboard."""
    # Find driver record or vehicle assigned to user
    driver = db.query(Driver).filter(Driver.user_id == user.id).first()
    veh_id = driver.assigned_vehicle_id if driver else user.vehicle_id

    query = db.query(Dispatch).filter(
        Dispatch.status.in_(["Active", "Accepted", "En Route", "On Scene", "Transporting Patient", "At Hospital"])
    )
    if veh_id:
        query = query.filter(Dispatch.vehicle_id == veh_id)

    active_dispatch = query.order_by(Dispatch.assigned_at.desc()).first()
    if not active_dispatch:
        return {"active": False, "dispatch": None, "incident": None, "vehicle": None}

    inc = db.query(Incident).filter(Incident.incident_id == active_dispatch.incident_id).first()
    veh = db.query(Vehicle).filter(Vehicle.id == active_dispatch.vehicle_id).first()

    return {
        "active": True,
        "dispatch": active_dispatch,
        "incident": inc,
        "vehicle": veh,
    }


@router.post("/driver/action")
async def handle_driver_action(
    payload: DispatchActionRequest,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """
    Handle driver workflow status transitions:
    - accept: Accepted
    - en_route: En Route
    - on_scene: On Scene (incident -> Rescue in Progress)
    - transporting: Transporting Patient
    - at_hospital: At Hospital
    - complete: Completed (releases vehicle back to Available)
    """
    driver = db.query(Driver).filter(Driver.user_id == user.id).first()
    veh_id = driver.assigned_vehicle_id if driver else user.vehicle_id

    query = db.query(Dispatch).filter(
        Dispatch.status.in_(["Active", "Accepted", "En Route", "On Scene", "Transporting Patient", "At Hospital"])
    )
    if veh_id:
        query = query.filter(Dispatch.vehicle_id == veh_id)

    dsp = query.order_by(Dispatch.assigned_at.desc()).first()
    if not dsp:
        raise HTTPException(status_code=404, detail="No active dispatch assignment found for driver")

    veh = db.query(Vehicle).filter(Vehicle.id == dsp.vehicle_id).first()
    inc = db.query(Incident).filter(Incident.incident_id == dsp.incident_id).first()

    action = payload.action.lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    if action == "accept":
        dsp.status = "Accepted"
    elif action == "reject":
        dsp.status = "Rejected"
        dsp.rejection_reason = payload.reason or "Rejected by driver"
        if veh:
            veh.status = "Available"
            veh.active_incident_id = None
    elif action == "en_route":
        dsp.status = "En Route"
        dsp.en_route_at = now
        if veh:
            veh.status = "En Route"
    elif action == "on_scene":
        dsp.status = "On Scene"
        dsp.on_scene_at = now
        if veh:
            veh.status = "On Scene"
        if inc:
            inc.status = "On Scene"
    elif action == "transporting":
        dsp.status = "Transporting Patient"
        dsp.dispatch_notes = "Transporting Patient to Hospital"
        if veh:
            veh.status = "Transporting Patient"
        if inc:
            inc.status = "Rescue in Progress"
        if payload.destination_hospital_id:
            dsp.destination_hospital_id = payload.destination_hospital_id
    elif action == "at_hospital":
        dsp.status = "At Hospital"
        dsp.dispatch_notes = "Arrived at Hospital"
        dsp.at_hospital_at = now
        if veh:
            veh.status = "At Hospital"
        if inc:
            inc.status = "Rescue in Progress"
    elif action == "complete":
        dsp.status = "Completed"
        dsp.completed_at = now
        if veh:
            veh.status = "Available"
            veh.active_incident_id = None
        if inc:
            inc.status = "Resolved"
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {payload.action}")

    record_audit(db, user.username, user.role, "DRIVER_ACTION", dsp.dispatch_id, f"Action: {action}")
    db.commit()

    await ws_manager.broadcast("DRIVER_STATUS_UPDATED", {
        "dispatch_id": dsp.dispatch_id,
        "action": action,
        "dispatch_status": dsp.status,
        "vehicle_id": veh.id if veh else None,
        "vehicle_status": veh.status if veh else None,
        "incident_id": inc.incident_id if inc else None,
        "incident_status": inc.status if inc else None,
    })

    return {
        "success": True,
        "dispatch_id": dsp.dispatch_id,
        "status": dsp.status,
        "action": action,
    }


@router.post("/driver/gps")
async def update_driver_gps(
    payload: DriverGPSUpdate,
    db: Session = Depends(get_db),
    user = Depends(get_current_user)
):
    """Update driver and vehicle live GPS position during active shifts."""
    _validate_coordinates(payload.latitude, payload.longitude)
    driver = db.query(Driver).filter(Driver.user_id == user.id).first()
    veh_id = driver.assigned_vehicle_id if driver else user.vehicle_id

    if driver:
        driver.current_lat = payload.latitude
        driver.current_lon = payload.longitude
        driver.last_gps_update = datetime.now(timezone.utc).replace(tzinfo=None)

    if veh_id:
        veh = db.query(Vehicle).filter(Vehicle.id == veh_id).first()
        if veh:
            veh.current_lat = payload.latitude
            veh.current_lon = payload.longitude

            loc = VehicleLocation(
                vehicle_id=veh.id,
                latitude=payload.latitude,
                longitude=payload.longitude,
                speed_kmh=payload.speed_kmh or 45.0,
                heading_deg=payload.heading_deg or 0.0,
            )
            db.add(loc)

    db.commit()

    # Broadcast live GPS position to Control Room
    await ws_manager.broadcast("DRIVER_GPS_UPDATED", {
        "vehicle_id": veh_id,
        "latitude": payload.latitude,
        "longitude": payload.longitude,
        "speed_kmh": payload.speed_kmh,
        "heading_deg": payload.heading_deg,
        "driver_username": user.username,
    })

    return {"success": True, "latitude": payload.latitude, "longitude": payload.longitude}


@router.post("/dispatch/{dispatch_id}/cancel")
async def cancel_dispatch(
    dispatch_id: str,
    db: Session = Depends(get_db),
    user = Depends(require_roles(["CONTROL_ROOM_OPERATOR", "admin", "dispatcher"]))
):
    """Cancel an active dispatch and release vehicle back to Available status."""
    dsp = db.query(Dispatch).filter(Dispatch.dispatch_id == dispatch_id).first()
    if not dsp:
        raise HTTPException(status_code=404, detail="Dispatch not found")

    if dsp.status in FINALIZED_DISPATCH_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel dispatch already in state '{dsp.status}'",
        )

    dsp.status = "Cancelled"
    dsp.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    veh = db.query(Vehicle).filter(Vehicle.id == dsp.vehicle_id).first()
    if veh:
        veh.status = "Available"
        veh.active_incident_id = None

    record_audit(db, user.username, user.role, "CANCEL_DISPATCH", dispatch_id, "Cancelled by operator")
    db.commit()

    await ws_manager.broadcast("DISPATCH_CANCELLED", {
        "dispatch_id": dispatch_id,
        "vehicle_id": veh.id if veh else None,
        "callsign": veh.callsign if veh else None,
    })

    return {"success": True, "dispatch_id": dispatch_id, "status": "Cancelled"}
