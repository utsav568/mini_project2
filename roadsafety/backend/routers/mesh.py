"""
roadsafety/backend/routers/mesh.py
==================================
V2X BLE / RF Mesh Protocol Simulator endpoints with CRC-32 validation and CAP JSON.
"""

import json
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db, BASE_DIR
from ..models import V2XMeshNode, V2XRelayLog, User
from ..schemas import MeshSimulateRequest, MeshSimulateResponse
from ..security import require_roles, record_audit

import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.mesh_simulator import MeshProtocolSimulator

router = APIRouter(prefix="/api/mesh", tags=["V2X Mesh Protocol Inspector"])
_mesh_simulator = MeshProtocolSimulator(seed=42)


@router.post("/simulate", response_model=MeshSimulateResponse)
def simulate_v2x_transmission(payload: MeshSimulateRequest, db: Session = Depends(get_db)):
    """Simulate an ad-hoc multi-hop BLE mesh emergency broadcast."""
    if not (-90.0 <= payload.latitude <= 90.0) or not (-180.0 <= payload.longitude <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Invalid GPS coordinates: latitude must be in [-90, 90] and longitude in [-180, 180]",
        )
    urgency = max(0.0, min(10.0, float(payload.urgency_index)))
    num_hops = payload.hops if payload.hops is not None else 4
    if not (1 <= num_hops <= 10):
        raise HTTPException(status_code=400, detail="hops must be between 1 and 10")

    res = _mesh_simulator.transmit_sync(
        latitude=payload.latitude,
        longitude=payload.longitude,
        urgency=urgency,
        num_hops=num_hops,
        incident_type=payload.incident_type or "Road Accident",
    )

    # Save to relay log table
    log = V2XRelayLog(
        total_hops=res.total_hops,
        hops_completed=res.hops_completed,
        delivery_ratio=res.delivery_ratio,
        total_latency_ms=res.total_latency_ms,
        raw_payload_hex=res.raw_payload_hex,
        final_status=res.final_status,
        hop_details_json=json.dumps([
            {"hop": h.hop_number, "relay": h.relay_node_id, "status": h.status, "latency": h.latency_ms}
            for h in res.hop_logs
        ]),
    )
    db.add(log)
    db.commit()

    hop_logs_data = [
        {
            "hop_number": h.hop_number,
            "relay_node_id": h.relay_node_id,
            "status": h.status,
            "latency_ms": round(h.latency_ms, 1),
            "distance_m": h.distance_to_next,
            "rssi_dbm": h.rssi_dbm,
            "retransmits": h.retransmit_count,
            "crc_expected": h.crc_expected,
            "crc_received": h.crc_received,
            "notes": h.notes,
        }
        for h in res.hop_logs
    ]

    return {
        "success": res.success,
        "total_hops": res.total_hops,
        "hops_completed": res.hops_completed,
        "total_latency_ms": res.total_latency_ms,
        "delivery_status": res.final_status,
        "raw_payload_hex": res.raw_payload_hex,
        "cap_alert_json": res.cap_alert_json,
        "hop_logs": hop_logs_data,
    }


ALLOWED_NODE_TYPES = ("RSU", "Ambulance", "Police_Vehicle", "Transit_Bus", "Private_EV")
ALLOWED_NODE_STATUSES = ("Online", "Degraded", "Offline")


class MeshNodeCreate(BaseModel):
    node_id: str
    node_type: str
    label: str
    lat: float
    lon: float
    firmware_version: Optional[str] = "v2.5-vanet"
    tx_power_dbm: Optional[float] = 20.0


class MeshNodeStatusUpdate(BaseModel):
    status: str


@router.get("/nodes")
def list_mesh_nodes(db: Session = Depends(get_db)):
    """Retrieve all smart roadside units and vehicular relay transceivers."""
    return db.query(V2XMeshNode).order_by(V2XMeshNode.node_type).all()


@router.post("/nodes")
def register_mesh_node(
    payload: MeshNodeCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Register a new V2X RSU or vehicular mesh relay node."""
    node_id = (payload.node_id or "").strip().upper()
    if not node_id:
        raise HTTPException(status_code=400, detail="node_id is required")
    if payload.node_type not in ALLOWED_NODE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid node_type '{payload.node_type}'. Must be one of {ALLOWED_NODE_TYPES}",
        )
    if not (-90.0 <= payload.lat <= 90.0) or not (-180.0 <= payload.lon <= 180.0):
        raise HTTPException(status_code=400, detail="Invalid GPS coordinates for mesh node")
    if db.query(V2XMeshNode).filter(V2XMeshNode.node_id == node_id).first():
        raise HTTPException(status_code=400, detail=f"Mesh node '{node_id}' already exists")

    node = V2XMeshNode(
        node_id=node_id,
        node_type=payload.node_type,
        label=(payload.label or node_id).strip(),
        lat=payload.lat,
        lon=payload.lon,
        firmware_version=payload.firmware_version or "v2.5-vanet",
        tx_power_dbm=float(payload.tx_power_dbm if payload.tx_power_dbm is not None else 20.0),
        status="Online",
    )
    db.add(node)
    record_audit(db, user.username, user.role, "REGISTER_MESH_NODE", node_id, payload.node_type)
    db.commit()
    db.refresh(node)
    return {
        "success": True,
        "node_id": node.node_id,
        "node_type": node.node_type,
        "label": node.label,
        "lat": node.lat,
        "lon": node.lon,
        "status": node.status,
    }


@router.patch("/nodes/{node_id}/status")
def update_mesh_node_status(
    node_id: str,
    payload: MeshNodeStatusUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Toggle operational status of a V2X mesh node."""
    node = db.query(V2XMeshNode).filter(V2XMeshNode.node_id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Mesh node not found")
    if payload.status not in ALLOWED_NODE_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid node status '{payload.status}'. Must be one of {ALLOWED_NODE_STATUSES}",
        )
    node.status = payload.status
    record_audit(db, user.username, user.role, "UPDATE_MESH_NODE", node.node_id, f"status={node.status}")
    db.commit()
    db.refresh(node)
    return {"success": True, "node_id": node.node_id, "status": node.status}


@router.get("/summary")
def get_mesh_summary(db: Session = Depends(get_db)):
    """Return V2X mesh network health, node counts by status/type, and relay performance averages."""
    nodes = db.query(V2XMeshNode).all()
    logs = db.query(V2XRelayLog).all()

    by_status = {}
    by_type = {}
    for n in nodes:
        by_status[n.status] = by_status.get(n.status, 0) + 1
        by_type[n.node_type] = by_type.get(n.node_type, 0) + 1

    avg_latency = round(sum(float(l.total_latency_ms or 0.0) for l in logs) / len(logs), 2) if logs else 0.0
    avg_delivery = round(sum(float(l.delivery_ratio or 0.0) for l in logs) / len(logs), 3) if logs else 0.0

    return {
        "total_nodes": len(nodes),
        "online_nodes": by_status.get("Online", 0),
        "by_status": by_status,
        "by_type": by_type,
        "total_transmissions": len(logs),
        "avg_latency_ms": avg_latency,
        "avg_delivery_ratio": avg_delivery,
    }


class MeshNodeFirmwareUpdate(BaseModel):
    firmware_version: str


@router.patch("/nodes/{node_id}/firmware")
def update_mesh_node_firmware(
    node_id: str,
    payload: MeshNodeFirmwareUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Update firmware version metadata for a V2X mesh node."""
    node = db.query(V2XMeshNode).filter(V2XMeshNode.node_id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Mesh node not found")
    fw = (payload.firmware_version or "").strip()
    if not fw:
        raise HTTPException(status_code=400, detail="firmware_version cannot be empty")
    node.firmware_version = fw
    record_audit(db, user.username, user.role, "UPDATE_MESH_FIRMWARE", node.node_id, fw)
    db.commit()
    db.refresh(node)
    return {"success": True, "node_id": node.node_id, "firmware_version": node.firmware_version}


@router.delete("/nodes/{node_id}")
def delete_mesh_node(
    node_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Remove a decommissioned (Offline) V2X mesh node."""
    node = db.query(V2XMeshNode).filter(V2XMeshNode.node_id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Mesh node not found")
    if node.status == "Online":
        raise HTTPException(status_code=400, detail="Cannot delete an Online mesh node; mark it Offline first")
    db.delete(node)
    record_audit(db, admin.username, admin.role, "DELETE_MESH_NODE", node_id, "removed")
    db.commit()
    return {"success": True, "deleted_node_id": node_id}


@router.get("/failures")
def list_relay_failures(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Retrieve V2X relay logs that did not finish with DELIVERED status."""
    logs = (
        db.query(V2XRelayLog)
        .filter(V2XRelayLog.final_status != "DELIVERED")
        .order_by(V2XRelayLog.timestamp.desc())
        .limit(limit)
        .all()
    )
    return {"count": len(logs), "failures": logs}


@router.get("/logs")
def list_relay_logs(
    limit: int = Query(50, ge=1, le=200, description="Maximum number of relay logs to return"),
    db: Session = Depends(get_db),
):
    """Retrieve recent V2X mesh transmission records."""
    return db.query(V2XRelayLog).order_by(V2XRelayLog.timestamp.desc()).limit(limit).all()
