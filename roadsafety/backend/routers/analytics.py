"""
roadsafety/backend/routers/analytics.py
======================================
Real-time KPI summaries, operational charts data, and CSV report export.
"""

import io
import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session
from sqlalchemy import func

from ..database import get_db
from ..models import Incident, Vehicle, Hospital, Dispatch, AuditLog, User
from ..schemas import KPISummary
from ..security import require_roles

router = APIRouter(prefix="/api/analytics", tags=["Operations Analytics"])

ACTIVE_VEHICLE_STATUSES = [
    "Assigned", "En Route", "On Scene", "Transporting Patient", "At Hospital"
]


def _compute_avg_response_time_min(db: Session) -> float:
    """Compute average dispatch-to-scene response time in minutes."""
    completed = db.query(Dispatch).filter(
        Dispatch.assigned_at.isnot(None),
        Dispatch.on_scene_at.isnot(None),
    ).all()
    durations = [
        (d.on_scene_at - d.assigned_at).total_seconds() / 60.0
        for d in completed
        if d.on_scene_at >= d.assigned_at
    ]
    if durations:
        return round(sum(durations) / len(durations), 2)

    # Fallback to average planned route ETA when no on-scene timestamps exist yet
    avg_eta = db.query(func.avg(Dispatch.route_time_min)).filter(
        Dispatch.route_time_min.isnot(None)
    ).scalar()
    return round(float(avg_eta), 2) if avg_eta is not None else 0.0


def _apply_incident_filters(query, status: Optional[str], severity: Optional[str]):
    if status:
        query = query.filter(Incident.status == status)
    if severity:
        query = query.filter(Incident.severity == severity)
    return query


@router.get("/kpis", response_model=KPISummary)
def get_kpis(db: Session = Depends(get_db)):
    """Compute live emergency response operational KPIs."""
    total_inc = db.query(Incident).count()
    active_inc = db.query(Incident).filter(~Incident.status.in_(["Resolved", "Cancelled", "Rejected"])).count()
    critical_inc = db.query(Incident).filter(Incident.urgency_index >= 7.5).count()

    avail_veh = db.query(Vehicle).filter(Vehicle.status == "Available").count()
    disp_veh = db.query(Vehicle).filter(Vehicle.status.in_(ACTIVE_VEHICLE_STATUSES)).count()

    icu_avail = db.query(func.sum(Hospital.available_icu_beds)).scalar() or 0
    icu_total = db.query(func.sum(Hospital.total_icu_beds)).scalar() or 0

    return {
        "total_incidents": total_inc,
        "active_emergencies": active_inc,
        "critical_incidents": critical_inc,
        "available_vehicles": avail_veh,
        "dispatched_vehicles": disp_veh,
        "available_icu_beds": int(icu_avail),
        "total_icu_beds": int(icu_total),
        "average_response_time_min": _compute_avg_response_time_min(db),
    }


@router.get("/summary")
def get_analytics_summary(db: Session = Depends(get_db)):
    """Retrieve structured data for dashboards and chart visualizations."""
    severity_counts = db.query(Incident.severity, func.count(Incident.incident_id)).group_by(Incident.severity).all()
    category_counts = db.query(Incident.category, func.count(Incident.incident_id)).group_by(Incident.category).all()
    status_counts = db.query(Incident.status, func.count(Incident.incident_id)).group_by(Incident.status).all()

    total_vehicles = db.query(Vehicle).count()
    active_vehicles = db.query(Vehicle).filter(Vehicle.status.in_(ACTIVE_VEHICLE_STATUSES)).count()
    vehicle_utilization_pct = round((active_vehicles / total_vehicles) * 100.0, 1) if total_vehicles else 0.0

    total_icu = db.query(func.sum(Hospital.total_icu_beds)).scalar() or 0
    avail_icu = db.query(func.sum(Hospital.available_icu_beds)).scalar() or 0
    occupied_icu = max(0, int(total_icu) - int(avail_icu))
    hospital_icu_occupancy_pct = round((occupied_icu / int(total_icu)) * 100.0, 1) if total_icu else 0.0

    return {
        "severity_distribution": [{"name": s[0] or "Unknown", "value": s[1]} for s in severity_counts],
        "category_distribution": [{"name": c[0] or "Unknown", "value": c[1]} for c in category_counts],
        "status_distribution": [{"name": st[0] or "Unknown", "value": st[1]} for st in status_counts],
        "vehicle_utilization_pct": vehicle_utilization_pct,
        "hospital_icu_occupancy_pct": hospital_icu_occupancy_pct,
    }


@router.get("/export/csv")
def export_incidents_csv(
    status: Optional[str] = Query(None, description="Filter by incident status"),
    severity: Optional[str] = Query(None, description="Filter by incident severity"),
    db: Session = Depends(get_db),
):
    """Export incident records as a downloadable CSV file with optional filters."""
    query = _apply_incident_filters(db.query(Incident), status, severity)
    incidents = query.order_by(Incident.created_at.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Incident ID", "Category", "Severity", "Urgency Index", "Status",
        "Landmark", "Latitude", "Longitude", "Witness Name", "Witness Phone",
        "Vehicles", "Casualties", "Reported By", "Verified By", "Created At"
    ])

    for inc in incidents:
        writer.writerow([
            inc.incident_id, inc.category, inc.severity, f"{inc.urgency_index:.2f}",
            inc.status, inc.landmark, inc.latitude, inc.longitude,
            inc.witness_name, inc.witness_phone, inc.vehicles_involved,
            inc.casualties_count, inc.reported_by, inc.verified_by or "",
            inc.created_at.isoformat() if inc.created_at else ""
        ])

    csv_data = output.getvalue()
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=incidents_export_{int(datetime.now(timezone.utc).timestamp())}.csv"}
    )


@router.get("/export/json")
def export_incidents_json(
    status: Optional[str] = Query(None, description="Filter by incident status"),
    severity: Optional[str] = Query(None, description="Filter by incident severity"),
    db: Session = Depends(get_db),
):
    """Export incident records as structured JSON with optional filters."""
    query = _apply_incident_filters(db.query(Incident), status, severity)
    incidents = query.order_by(Incident.created_at.desc()).all()

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "filters": {"status": status, "severity": severity},
        "count": len(incidents),
        "incidents": [
            {
                "incident_id": inc.incident_id,
                "category": inc.category,
                "severity": inc.severity,
                "urgency_index": round(float(inc.urgency_index or 0.0), 2),
                "status": inc.status,
                "landmark": inc.landmark,
                "latitude": inc.latitude,
                "longitude": inc.longitude,
                "witness_name": inc.witness_name,
                "witness_phone": inc.witness_phone,
                "vehicles_involved": inc.vehicles_involved,
                "casualties_count": inc.casualties_count,
                "reported_by": inc.reported_by,
                "verified_by": inc.verified_by,
                "created_at": inc.created_at.isoformat() if inc.created_at else None,
            }
            for inc in incidents
        ],
    }


@router.get("/trends")
def get_incident_trends(
    days: int = Query(7, ge=1, le=90, description="Number of past days to aggregate"),
    db: Session = Depends(get_db),
):
    """Aggregate daily incident volume and severity breakdown for trend charts."""
    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=days - 1)
    start_dt = datetime.combine(start_date, datetime.min.time())

    incidents = db.query(Incident).filter(Incident.created_at >= start_dt).all()
    buckets = {
        (start_date + timedelta(days=i)).isoformat(): {
            "date": (start_date + timedelta(days=i)).isoformat(),
            "total": 0,
            "by_severity": defaultdict(int),
        }
        for i in range(days)
    }

    for inc in incidents:
        if not inc.created_at:
            continue
        day_key = inc.created_at.date().isoformat()
        if day_key in buckets:
            buckets[day_key]["total"] += 1
            buckets[day_key]["by_severity"][inc.severity or "Unknown"] += 1

    return {
        "days": days,
        "start_date": start_date.isoformat(),
        "end_date": today.isoformat(),
        "series": [
            {
                "date": item["date"],
                "total": item["total"],
                "by_severity": dict(item["by_severity"]),
            }
            for item in buckets.values()
        ],
    }


@router.get("/hotspots")
def get_incident_hotspots(
    precision: int = Query(2, ge=1, le=4, description="Decimal rounding precision for grid clustering"),
    active_only: bool = Query(False, description="Include only active emergencies"),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Aggregate incidents into spatial grid cells to identify high-risk accident hotspots."""
    query = db.query(Incident)
    if active_only:
        query = query.filter(~Incident.status.in_(["Resolved", "Cancelled", "Rejected"]))

    severity_rank = {"Low": 1, "Minor": 1, "Moderate": 2, "Severe": 3, "Critical": 4}
    cells = {}
    for inc in query.all():
        key = (round(float(inc.latitude), precision), round(float(inc.longitude), precision))
        if key not in cells:
            cells[key] = {
                "lat_sum": 0.0,
                "lon_sum": 0.0,
                "urgency_sum": 0.0,
                "count": 0,
                "max_severity": "Low",
                "max_rank": 0,
                "landmarks": set(),
            }
        c = cells[key]
        c["lat_sum"] += float(inc.latitude)
        c["lon_sum"] += float(inc.longitude)
        c["urgency_sum"] += float(inc.urgency_index or 0.0)
        c["count"] += 1
        rank = severity_rank.get(inc.severity or "Low", 1)
        if rank > c["max_rank"]:
            c["max_rank"] = rank
            c["max_severity"] = inc.severity or "Low"
        if inc.landmark:
            c["landmarks"].add(inc.landmark)

    hotspots = [
        {
            "grid_lat": key[0],
            "grid_lon": key[1],
            "centroid_lat": round(c["lat_sum"] / c["count"], 5),
            "centroid_lon": round(c["lon_sum"] / c["count"], 5),
            "incident_count": c["count"],
            "avg_urgency_index": round(c["urgency_sum"] / c["count"], 2),
            "max_severity": c["max_severity"],
            "landmarks": sorted(c["landmarks"])[:3],
        }
        for key, c in cells.items()
    ]
    hotspots.sort(key=lambda h: (h["incident_count"], h["avg_urgency_index"]), reverse=True)
    return {
        "precision": precision,
        "total_clusters": len(hotspots),
        "hotspots": hotspots[:limit],
    }


@router.get("/sla-compliance")
def get_sla_compliance(db: Session = Depends(get_db)):
    """Compute golden-hour SLA compliance across dispatches with on-scene timestamps."""
    dispatches = (
        db.query(Dispatch)
        .filter(Dispatch.assigned_at.isnot(None), Dispatch.on_scene_at.isnot(None))
        .all()
    )
    inc_map = {
        inc.incident_id: inc
        for inc in db.query(Incident).all()
    }

    total = 0
    on_time = 0
    breached = 0
    by_severity = {}
    for d in dispatches:
        if d.on_scene_at < d.assigned_at:
            continue
        inc = inc_map.get(d.incident_id)
        sla_min = float(inc.golden_hour_sla_min) if inc and inc.golden_hour_sla_min else 15.0
        sev = (inc.severity if inc and inc.severity else "Unknown")
        response_min = (d.on_scene_at - d.assigned_at).total_seconds() / 60.0

        total += 1
        met = response_min <= sla_min
        if met:
            on_time += 1
        else:
            breached += 1

        bucket = by_severity.setdefault(sev, {"total": 0, "on_time": 0, "breached": 0, "sum_min": 0.0})
        bucket["total"] += 1
        bucket["on_time"] += 1 if met else 0
        bucket["breached"] += 0 if met else 1
        bucket["sum_min"] += response_min

    compliance_pct = round((on_time / total) * 100.0, 1) if total else 0.0
    breakdown = [
        {
            "severity": sev,
            "total": stats["total"],
            "on_time": stats["on_time"],
            "breached": stats["breached"],
            "compliance_pct": round((stats["on_time"] / stats["total"]) * 100.0, 1),
            "avg_response_min": round(stats["sum_min"] / stats["total"], 2),
        }
        for sev, stats in sorted(by_severity.items())
    ]

    return {
        "evaluated_dispatches": total,
        "on_time_count": on_time,
        "breached_count": breached,
        "overall_compliance_pct": compliance_pct,
        "by_severity": breakdown,
    }


@router.get("/fleet-performance")
def get_fleet_performance(db: Session = Depends(get_db)):
    """Return per-vehicle dispatch totals, completed missions, response time, and distance."""
    vehicles = db.query(Vehicle).all()
    dispatches = db.query(Dispatch).all()

    stats = {
        v.id: {
            "vehicle_id": v.id,
            "callsign": v.callsign,
            "vehicle_type": v.vehicle_type,
            "status": v.status,
            "total_dispatches": 0,
            "completed_dispatches": 0,
            "cancelled_dispatches": 0,
            "total_distance_km": 0.0,
            "response_times": [],
        }
        for v in vehicles
    }

    for d in dispatches:
        s = stats.get(d.vehicle_id)
        if not s:
            continue
        s["total_dispatches"] += 1
        if d.status == "Completed":
            s["completed_dispatches"] += 1
        elif d.status in ("Cancelled", "Rejected"):
            s["cancelled_dispatches"] += 1
        s["total_distance_km"] += float(d.route_distance_km or 0.0)
        if d.assigned_at and d.on_scene_at and d.on_scene_at >= d.assigned_at:
            s["response_times"].append((d.on_scene_at - d.assigned_at).total_seconds() / 60.0)

    leaderboard = []
    for s in stats.values():
        rt = s.pop("response_times")
        s["total_distance_km"] = round(s["total_distance_km"], 2)
        s["avg_response_time_min"] = round(sum(rt) / len(rt), 2) if rt else 0.0
        leaderboard.append(s)

    leaderboard.sort(
        key=lambda item: (item["completed_dispatches"], item["total_dispatches"], -item["avg_response_time_min"]),
        reverse=True,
    )
    return {"count": len(leaderboard), "fleet": leaderboard}


@router.get("/hourly")
def get_hourly_distribution(db: Session = Depends(get_db)):
    """Aggregate incident counts across the 24 hours of the day to surface peak periods."""
    buckets = {h: 0 for h in range(24)}
    for inc in db.query(Incident).all():
        if inc.created_at:
            buckets[int(inc.created_at.hour)] += 1
    peak_hour = max(buckets, key=lambda h: buckets[h]) if any(buckets.values()) else None
    return {
        "peak_hour": peak_hour,
        "series": [{"hour": h, "count": buckets[h]} for h in range(24)],
    }


@router.get("/matrix")
def get_category_severity_matrix(db: Session = Depends(get_db)):
    """Return cross-tabulated counts of incidents by category and severity."""
    matrix = {}
    for inc in db.query(Incident).all():
        cat = inc.category or "Unknown"
        sev = inc.severity or "Unknown"
        row = matrix.setdefault(cat, {})
        row[sev] = row.get(sev, 0) + 1
    return {
        "categories": len(matrix),
        "matrix": [
            {"category": cat, "by_severity": counts, "total": sum(counts.values())}
            for cat, counts in sorted(matrix.items())
        ],
    }


@router.get("/impact")
def get_incident_impact_summary(db: Session = Depends(get_db)):
    """Aggregate total casualties, vehicles involved, and multi-casualty incidents."""
    items = db.query(Incident).all()
    total_cas = sum(int(i.casualties_count or 0) for i in items)
    total_veh = sum(int(i.vehicles_involved or 0) for i in items)
    multi_cas = sum(1 for i in items if int(i.casualties_count or 0) >= 2)
    avg_cas = round(total_cas / len(items), 2) if items else 0.0
    return {
        "total_incidents": len(items),
        "total_casualties": total_cas,
        "total_vehicles_involved": total_veh,
        "multi_casualty_incidents": multi_cas,
        "avg_casualties_per_incident": avg_cas,
    }


@router.get("/vehicle-types")
def get_vehicle_type_utilization(db: Session = Depends(get_db)):
    """Compute fleet count, active units, and utilization percentage per vehicle type."""
    groups = {}
    for v in db.query(Vehicle).all():
        t = v.vehicle_type or "unknown"
        g = groups.setdefault(t, {"vehicle_type": t, "total": 0, "active": 0, "available": 0})
        g["total"] += 1
        if v.status in ACTIVE_VEHICLE_STATUSES:
            g["active"] += 1
        elif v.status == "Available":
            g["available"] += 1
    breakdown = []
    for g in sorted(groups.values(), key=lambda x: x["vehicle_type"]):
        g["utilization_pct"] = round((g["active"] / g["total"]) * 100.0, 1) if g["total"] else 0.0
        breakdown.append(g)
    return {"count": len(breakdown), "vehicle_types": breakdown}


@router.get("/audit-logs")
def list_audit_logs(
    action: Optional[str] = Query(None, description="Filter by audit action name"),
    limit: int = Query(50, ge=1, le=500, description="Maximum number of logs to return"),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Retrieve immutable system audit log entries (admin/operator only)."""
    query = db.query(AuditLog)
    if action:
        query = query.filter(AuditLog.action == action.strip().upper())
    logs = query.order_by(AuditLog.timestamp.desc()).limit(limit).all()

    return {
        "count": len(logs),
        "logs": [
            {
                "id": log.id,
                "timestamp": log.timestamp.isoformat() if log.timestamp else None,
                "username": log.username,
                "role": log.role,
                "action": log.action,
                "target_entity": log.target_entity,
                "details": log.details,
                "ip_address": log.ip_address,
            }
            for log in logs
        ],
    }
