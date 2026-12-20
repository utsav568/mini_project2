"""
roadsafety/backend/routers/routing.py
=====================================
Routing and nearest-facility locator endpoints using the Delhi NCR Road Network Graph.
"""

import math
from fastapi import APIRouter, HTTPException
from ..schemas import RouteRequest, RouteResponse
from ..database import BASE_DIR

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
