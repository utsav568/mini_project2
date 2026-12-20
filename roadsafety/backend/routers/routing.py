"""
roadsafety/backend/routers/routing.py
=====================================
Routing and nearest-facility locator endpoints using the Delhi NCR Road Network Graph.
"""

import math
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from ..database import get_db, BASE_DIR
from ..models import Hospital
from ..schemas import RouteRequest, RouteResponse

import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.routing_engine import GraphRoutingEngine

router = APIRouter(prefix="/api/routing", tags=["Smart Routing"])
_router_engine = GraphRoutingEngine(seed=42)


def _validate_coords(lat: float, lon: float, label: str = "GPS") -> None:
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {label} coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )


def _path_distance_km(coords: list) -> float:
    """Compute cumulative haversine distance (km) along a list of [lat, lon] points."""
    if len(coords) < 2:
        return 0.0
    total = 0.0
    r = 6371.0
    for (lat1, lon1), (lat2, lon2) in zip(coords, coords[1:]):
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1)
        dl = math.radians(lon2 - lon1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        total += 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(total, 2)


@router.post("/route", response_model=RouteResponse)
def compute_route(payload: RouteRequest):
    """
    Compute optimal road network route between coordinates using Dijkstra shortest path.
    Also returns the closest regional trauma center and evacuation route leg.
    """
    _validate_coords(payload.source_lat, payload.source_lon, "source")
    _validate_coords(payload.dest_lat, payload.dest_lon, "destination")

    src_node = _router_engine.find_nearest_node(payload.source_lat, payload.source_lon)
    tgt_node = _router_engine.find_nearest_node(payload.dest_lat, payload.dest_lon)

    route_res = _router_engine.route(
        source_node=src_node,
        target_node=tgt_node,
        vehicle_type=payload.vehicle_type or "ambulance",
    )

    coords = [[lat, lon] for lat, lon in route_res.path_coords]
    src_label = _router_engine.get_node_label(src_node)
    tgt_label = _router_engine.get_node_label(tgt_node)

    return {
        "route_found": True,
        "path_nodes": route_res.path,
        "path_coords": coords,
        "total_distance_km": _path_distance_km(coords),
        "estimated_time_min": route_res.estimated_time_min,
        "source_label": src_label,
        "dest_label": tgt_label,
        "nearest_hospital": route_res.nearest_hospital,
    }


@router.get("/nearest-hospital")
def get_nearest_hospital(latitude: float, longitude: float):
    """Locate the nearest trauma hospital to given GPS coordinates."""
    _validate_coords(latitude, longitude, "location")
    node = _router_engine.find_nearest_node(latitude, longitude)
    hosp_data, route_nodes, eta = _router_engine.get_nearest_hospital(node)
    return {
        "hospital": hosp_data,
        "eta_min": eta,
        "route_nodes": route_nodes,
    }


@router.get("/compare-hospitals")
def compare_hospital_routes(
    latitude: float = Query(..., description="Incident/ambulance latitude"),
    longitude: float = Query(..., description="Incident/ambulance longitude"),
    vehicle_type: str = Query("ambulance", description="Vehicle type for speed profile"),
    include_diversion: bool = Query(False, description="Include hospitals currently on Diversion"),
    db: Session = Depends(get_db),
):
    """Compare road-network routes, distances, and ETAs to all regional hospitals."""
    _validate_coords(latitude, longitude, "origin")
    src_node = _router_engine.find_nearest_node(latitude, longitude)

    hospitals_list = db.query(Hospital).all()
    options = []
    for h in hospitals_list:
        if not include_diversion and h.status == "Diversion":
            continue
        tgt_node = _router_engine.find_nearest_node(h.latitude, h.longitude)
        route_res = _router_engine.route(
            source_node=src_node,
            target_node=tgt_node,
            vehicle_type=vehicle_type or "ambulance",
        )
        coords = [[lat, lon] for lat, lon in route_res.path_coords]
        options.append({
            "hospital_id": h.id,
            "name": h.name,
            "status": h.status,
            "available_icu_beds": h.available_icu_beds,
            "available_general_beds": h.available_general_beds,
            "total_distance_km": _path_distance_km(coords),
            "estimated_time_min": route_res.estimated_time_min,
            "path_nodes_count": len(route_res.path),
        })

    options.sort(key=lambda item: (item["estimated_time_min"], item["total_distance_km"]))
    return {
        "origin": {"latitude": latitude, "longitude": longitude, "snapped_node": src_node},
        "vehicle_type": vehicle_type,
        "count": len(options),
        "options": options,
    }
