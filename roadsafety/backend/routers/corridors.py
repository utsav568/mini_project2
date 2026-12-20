"""
roadsafety/backend/routers/corridors.py
=======================================
Green Corridor & traffic signal preemption simulation router for high-priority
emergency ambulance transport across the Delhi NCR road network graph.
"""

import secrets
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..database import BASE_DIR
from ..models import User
from ..security import require_roles

import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.routing_engine import GraphRoutingEngine

router = APIRouter(prefix="/api/corridors", tags=["Green Corridors & Signal Preemption"])

_routing_engine = GraphRoutingEngine(seed=42)
_corridors_store: Dict[str, dict] = {}


class CorridorPlanRequest(BaseModel):
    incident_id: str
    source_lat: float
    source_lon: float
    dest_lat: float
    dest_lon: float
    vehicle_callsign: Optional[str] = "AMB-101"


@router.post("/plan")
def plan_green_corridor(
    payload: CorridorPlanRequest,
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Compute a signal-preemption green corridor plan between source and hospital coordinates."""
    if not (-90.0 <= payload.source_lat <= 90.0) or not (-180.0 <= payload.source_lon <= 180.0):
        raise HTTPException(status_code=400, detail="Invalid source GPS coordinates")
    if not (-90.0 <= payload.dest_lat <= 90.0) or not (-180.0 <= payload.dest_lon <= 180.0):
        raise HTTPException(status_code=400, detail="Invalid destination GPS coordinates")

    src_node = _routing_engine.find_nearest_node(payload.source_lat, payload.source_lon)
    tgt_node = _routing_engine.find_nearest_node(payload.dest_lat, payload.dest_lon)
    route_res = _routing_engine.route(source_node=src_node, target_node=tgt_node, vehicle_type="ambulance")

    signals = [
        {"node_id": n, "label": _routing_engine.get_node_label(n), "signal_state": "PLANNED"}
        for n in route_res.path
    ]
    time_saved_min = round(max(1.0, len(signals) * 0.45), 1)
    corridor_id = f"GRN-{secrets.randbelow(90000) + 10000}"
    record = {
        "corridor_id": corridor_id,
        "incident_id": payload.incident_id,
        "vehicle_callsign": (payload.vehicle_callsign or "AMB-101").strip(),
        "status": "Planned",
        "intersections_count": len(signals),
        "estimated_time_min": route_res.estimated_time_min,
        "estimated_time_saved_min": time_saved_min,
        "signals": signals,
        "created_by": user.username,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "activated_at": None,
        "released_at": None,
    }
    _corridors_store[corridor_id] = record
    return record


@router.get("")
def list_corridors(status: Optional[str] = Query(None)):
    """List planned, active, and released green corridors."""
    items = list(_corridors_store.values())
    if status:
        items = [c for c in items if c["status"].lower() == status.strip().lower()]
    return {"count": len(items), "corridors": items}
