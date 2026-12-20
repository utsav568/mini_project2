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
from ..websocket_manager import ws_manager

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


@router.get("/summary")
def get_corridors_summary():
    """Return green corridor counts and total estimated ambulance travel time saved."""
    items = list(_corridors_store.values())
    by_status = {"Planned": 0, "Active": 0, "Released": 0}
    total_saved = 0.0
    total_signals = 0
    for c in items:
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
        total_saved += float(c.get("estimated_time_saved_min") or 0.0)
        if c["status"] == "Active":
            total_signals += int(c.get("intersections_count") or 0)
    return {
        "total_corridors": len(items),
        "by_status": by_status,
        "active_preempted_signals": total_signals,
        "total_estimated_time_saved_min": round(total_saved, 1),
    }


@router.get("")
def list_corridors(status: Optional[str] = Query(None)):
    """List planned, active, and released green corridors."""
    items = list(_corridors_store.values())
    if status:
        items = [c for c in items if c["status"].lower() == status.strip().lower()]
    return {"count": len(items), "corridors": items}


@router.post("/{corridor_id}/activate")
async def activate_green_corridor(
    corridor_id: str,
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Switch all planned corridor intersections to GREEN preemption."""
    corridor = _corridors_store.get(corridor_id)
    if not corridor:
        raise HTTPException(status_code=404, detail="Green corridor not found")
    if corridor["status"] == "Released":
        raise HTTPException(status_code=400, detail="Cannot reactivate a released corridor")
    corridor["status"] = "Active"
    corridor["activated_at"] = datetime.now(timezone.utc).isoformat()
    for sig in corridor["signals"]:
        sig["signal_state"] = "GREEN_PREEMPTED"
    await ws_manager.broadcast("GREEN_CORRIDOR_ACTIVATED", {
        "corridor_id": corridor_id,
        "incident_id": corridor["incident_id"],
        "intersections_count": corridor["intersections_count"],
        "activated_by": user.username,
    })
    return {"success": True, "corridor": corridor}


@router.post("/{corridor_id}/release")
async def release_green_corridor(
    corridor_id: str,
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Release signal preemption and restore normal traffic cycle."""
    corridor = _corridors_store.get(corridor_id)
    if not corridor:
        raise HTTPException(status_code=404, detail="Green corridor not found")
    if corridor["status"] == "Released":
        raise HTTPException(status_code=400, detail="Corridor already released")
    corridor["status"] = "Released"
    corridor["released_at"] = datetime.now(timezone.utc).isoformat()
    for sig in corridor["signals"]:
        sig["signal_state"] = "NORMAL"
    await ws_manager.broadcast("GREEN_CORRIDOR_RELEASED", {
        "corridor_id": corridor_id,
        "released_by": user.username,
    })
    return {"success": True, "corridor": corridor}


@router.get("/intersections/{node_id}")
def check_intersection_preemption(node_id: int):
    """Check whether a road graph intersection is currently preempted by an active corridor."""
    active_matches = []
    for c in _corridors_store.values():
        if c["status"] != "Active":
            continue
        for sig in c["signals"]:
            if sig["node_id"] == node_id:
                active_matches.append({
                    "corridor_id": c["corridor_id"],
                    "incident_id": c["incident_id"],
                    "vehicle_callsign": c["vehicle_callsign"],
                    "signal_state": sig["signal_state"],
                })
    return {
        "node_id": node_id,
        "label": _routing_engine.get_node_label(node_id),
        "is_preempted": len(active_matches) > 0,
        "active_corridors": active_matches,
    }
