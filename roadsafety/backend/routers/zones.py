"""
roadsafety/backend/routers/zones.py
===================================
Delhi NCR emergency response zones, geofence lookup, incident density,
and regional fleet coverage endpoints.
"""

import math
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Hospital, Incident, Vehicle

router = APIRouter(prefix="/api/zones", tags=["Response Zones & Geofencing"])

RESPONSE_ZONES: List[dict] = [
    {
        "zone_id": "CENTRAL",
        "name": "Central Delhi Command Zone",
        "center_lat": 28.6289,
        "center_lon": 77.2065,
        "radius_km": 4.5,
        "priority_level": "High",
        "lead_station": "Connaught Place Fire & EMS HQ",
    },
    {
        "zone_id": "SOUTH",
        "name": "South Delhi Trauma Corridor",
        "center_lat": 28.5672,
        "center_lon": 77.2100,
        "radius_km": 5.0,
        "priority_level": "Critical",
        "lead_station": "AIIMS Rapid Deployment Depot",
    },
    {
        "zone_id": "EAST",
        "name": "East Delhi / Yamuna Expressway Hub",
        "center_lat": 28.6000,
        "center_lon": 77.2833,
        "radius_km": 5.5,
        "priority_level": "High",
        "lead_station": "DND Expressway Plaza Post",
    },
    {
        "zone_id": "SAKET",
        "name": "Saket & Outer Ring Road South",
        "center_lat": 28.5282,
        "center_lon": 77.2115,
        "radius_km": 4.5,
        "priority_level": "Moderate",
        "lead_station": "Saket Emergency Outpost",
    },
]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _get_zone_or_404(zone_id: str) -> dict:
    norm = (zone_id or "").strip().upper()
    for z in RESPONSE_ZONES:
        if z["zone_id"] == norm:
            return z
    raise HTTPException(status_code=404, detail=f"Response zone '{zone_id}' not found")


@router.get("")
def list_zones():
    """List all configured Delhi NCR emergency response zones."""
    return {"count": len(RESPONSE_ZONES), "zones": RESPONSE_ZONES}


@router.get("/summary")
def get_zones_summary(db: Session = Depends(get_db)):
    """Aggregate coverage readiness across all configured response zones."""
    zone_reports = [get_zone_coverage(z["zone_id"], db=db) for z in RESPONSE_ZONES]
    strained = sum(1 for r in zone_reports if r["coverage_status"] == "Strained")
    return {
        "total_zones": len(zone_reports),
        "adequate_zones": len(zone_reports) - strained,
        "strained_zones": strained,
        "zones": zone_reports,
    }


@router.get("/locate")
def locate_zone(
    latitude: float = Query(..., description="Latitude to locate"),
    longitude: float = Query(..., description="Longitude to locate"),
):
    """Determine which response zone covers the given GPS coordinates (or nearest zone)."""
    if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
        raise HTTPException(status_code=400, detail="Invalid GPS coordinates")
    ranked = []
    for z in RESPONSE_ZONES:
        dist_km = round(_haversine_km(latitude, longitude, z["center_lat"], z["center_lon"]), 2)
        ranked.append({**z, "distance_km": dist_km, "inside_zone": dist_km <= z["radius_km"]})
    ranked.sort(key=lambda item: item["distance_km"])
    nearest = ranked[0]
    matching = [z for z in ranked if z["inside_zone"]]
    return {
        "coordinates": {"latitude": latitude, "longitude": longitude},
        "inside_any_zone": len(matching) > 0,
        "matching_zones": matching,
        "nearest_zone": nearest,
    }


@router.get("/{zone_id}")
def get_zone(zone_id: str):
    """Retrieve configuration metadata for a specific response zone."""
    return _get_zone_or_404(zone_id)


@router.get("/{zone_id}/coverage")
def get_zone_coverage(zone_id: str, db: Session = Depends(get_db)):
    """Compute active incidents, available vehicles, and hospitals inside a response zone."""
    z = _get_zone_or_404(zone_id)
    lat_c, lon_c, rad = z["center_lat"], z["center_lon"], z["radius_km"]

    active_incidents = [
        inc for inc in db.query(Incident).filter(~Incident.status.in_(["Resolved", "Cancelled", "Rejected"])).all()
        if _haversine_km(lat_c, lon_c, inc.latitude, inc.longitude) <= rad
    ]
    fleet_in_zone = [
        v for v in db.query(Vehicle).all()
        if _haversine_km(lat_c, lon_c, v.current_lat, v.current_lon) <= rad
    ]
    available_in_zone = [v for v in fleet_in_zone if v.status == "Available"]
    hospitals_in_zone = [
        h for h in db.query(Hospital).all()
        if _haversine_km(lat_c, lon_c, h.latitude, h.longitude) <= rad
    ]

    return {
        "zone": z,
        "active_incidents_count": len(active_incidents),
        "total_vehicles_in_zone": len(fleet_in_zone),
        "available_vehicles_in_zone": len(available_in_zone),
        "hospitals_in_zone": len(hospitals_in_zone),
        "icu_beds_available": sum(int(h.available_icu_beds or 0) for h in hospitals_in_zone if h.status != "Diversion"),
        "coverage_status": "Adequate" if len(available_in_zone) >= len(active_incidents) else "Strained",
    }
