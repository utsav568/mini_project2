# 🚨 GuardianNodes RoadSoS — AI-Powered Emergency Response Ecosystem (Delhi NCR Node)

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-18.3-61DAFB.svg)](https://react.dev/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.67-FF4B4B.svg)](https://streamlit.io/)
[![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00.svg)](https://www.sqlalchemy.org/)
[![Status](https://img.shields.io/badge/status-ecosystem--ready-2ed573.svg)](#)

> **GuardianNodes RoadSoS** is a production-quality, multi-user emergency response ecosystem connecting citizens, control room dispatchers, emergency vehicle drivers, and regional trauma hospitals through a unified FastAPI backend and persistent relational database.

---

## 🏗️ 4 Interconnected Ecosystem Applications

```mermaid
graph TD
    A[Public Citizen Emergency App<br/>Port 8000 / Mobile-First] -->|Report Incident / GPS SOS| API[Central FastAPI Backend & WebSockets<br/>Port 8000]
    B[Driver Telematics PWA<br/>Port 8000 / PWA] -->|Accept Dispatch / Live GPS / Handover| API
    C[Hospital Management Portal<br/>Port 8000 / Portal] -->|Bed Allocation / Confirm Admission| API
    D[Tactical CAD Control Room<br/>Port 8501 / Streamlit] -->|Dispatch Approval / Live Map / Analytics| API
    API --> DB[(Shared Relational Database<br/>SQLite WAL / PostgreSQL)]
    API --> AI[AI Triage & Entity Extraction Engine]
    API --> ROUTE[Delhi NCR Dijkstra Road Routing Engine]
    API --> MESH[V2X BLE/RF Mesh Protocol Simulator]
```

1. **Public Emergency Reporting App** (`http://localhost:8000`):
   - Mobile-first citizen portal with large one-touch SOS button.
   - 8-step accident reporting with GPS auto-detection, interactive Leaflet map pin-drop, casualty counters, and evidence attachment.
   - Dual Hindi & English language toggle.
   - Real-time incident tracking stepper (`Reported` $\to$ `Verified` $\to$ `Dispatched` $\to$ `On Scene` $\to$ `Resolved`).

2. **Ambulance & Emergency Vehicle Driver PWA** (`http://localhost:8000` $\to$ Driver Tab):
   - Secure driver duty authentication (`medic / medic123`).
   - Active dispatch alert card with incident summary and destination hospital.
   - Turn-by-turn navigation map with GPS simulation test drive mode.
   - Operational workflow action buttons (`Accept Dispatch` $\to$ `En Route` $\to$ `Arrived at Scene` $\to$ `Patient Onboard` $\to$ `At Hospital` $\to$ `Complete Handover`).

3. **Hospital Management Portal** (`http://localhost:8000` $\to$ Hospital Tab):
   - Trauma center authorization (`aiims_admin / hospital123`).
   - Live ICU and General bed availability counters with diversion protocol controls.
   - Real-time incoming ambulance telemetry with estimated arrival times.
   - Transactional bed reservation queue preventing double bookings and negative bed counts.

4. **Tactical CAD Control Room** (`http://localhost:8501`):
   - Palantir-style emergency command center layout with 10 sidebar operational modules.
   - Interactive live Carto-darkmatter tactical map showing grid intersections, fleet units, hospitals, and crash sites.
   - Explainable AI triage analysis, double-dispatch prevention locks, and analytics export.

---

## ⚡ Quick Start & Run Commands

### 1. Single-Click Launch (Windows Batch or PowerShell)
Double-click:
- **`run_ecosystem.bat`** (Starts both FastAPI :8000 and Streamlit :8501)
- Or **`run_ecosystem.ps1`** in PowerShell.

### 2. Manual Command Line Startup

```powershell
# Step 1: Start Central FastAPI Backend & React Frontend (Port 8000)
.\roadsafety\venv\Scripts\python.exe -m uvicorn backend.main:app --app-dir roadsafety --port 8000 --host 0.0.0.0

# Step 2: Start Streamlit Control Room CAD (Port 8501)
.\roadsafety\venv\Scripts\streamlit.exe run roadsafety\app.py --server.port 8501
```

### 3. Run Automated Integration Verification

```powershell
# Run the 12-test automated ecosystem verification suite
.\roadsafety\venv\Scripts\python.exe roadsafety\test_ecosystem.py

# Run isolated backend unit tests (in-memory SQLite, safe to run anytime)
.\roadsafety\venv\Scripts\python.exe -m unittest discover -s roadsafety\tests -v
```

---

## 🔑 Default Operational Credentials

| Role | Username | Password | Access Scope |
| :--- | :--- | :--- | :--- |
| **Command Admin** | `admin` | `admin123` | Full CAD Control Room & System Administration |
| **CAD Dispatcher** | `operator` | `dispatch123` | Incident Verification, Fleet Dispatch, Bed Requests |
| **Ambulance Paramedic** | `medic` | `medic123` | Driver Navigation PWA, Turn-by-turn telemetry |
| **Hospital Trauma Chief** | `aiims_admin` | `hospital123` | Hospital Bed Reservation, Patient Admission |
| **Lead Engineer** | `utsav` | `utsav123` | System Architecture & Database Oversight |

---

## 📡 Central REST & WebSocket Endpoints

- `GET /api/health`: Live health diagnostics, DB connectivity check (`SELECT 1`), WebSocket count, and operational totals.
- `POST /api/auth/login`: User and driver authentication returning signed JWT.
- `POST /api/auth/register`: Public citizen self-registration with input validation and role restriction.
- `POST /api/auth/change-password`: Authenticated user password change.
- `GET /api/auth/profile` & `PATCH /api/auth/profile`: Citizen contact, emergency contact, and language preferences.
- `PATCH /api/auth/users/{user_id}/status`: Admin user account activation/deactivation toggle.
- `POST /api/incidents`: Public incident intake with automated on-device AI triage.
- `GET /api/incidents`: Filterable incident directory.
- `GET /api/incidents/nearby`: Haversine radius lookup for duplicate detection and clustering.
- `GET /api/incidents/priority-queue`: Active incidents ranked by urgency with live golden-hour SLA status.
- `GET /api/incidents/{id}/history`: Chronological status transition timeline.
- `POST /api/incidents/{id}/verify`: Control room verification or rejection.
- `PATCH /api/incidents/{id}/priority`: Manual operator severity, urgency, and SLA override with audit trail.
- `GET /api/vehicles`: Fleet unit status and current coordinates.
- `GET /api/vehicles/summary`: Fleet status/type counts, average fuel level, and low-fuel alerts.
- `GET /api/vehicles/nearest`: Ranked available emergency vehicles by estimated distance and ETA.
- `GET /api/vehicles/{vehicle_id}/history`: GPS telemetry breadcrumb trail.
- `PATCH /api/vehicles/{vehicle_id}/status`: Fuel level, station base, and maintenance status updates (active-dispatch guarded).
- `POST /api/vehicles/dispatch`: Concurrency-locked vehicle assignment.
- `POST /api/vehicles/driver/action`: Driver state transitions.
- `POST /api/vehicles/driver/gps`: Live driver telemetry updates.
- `GET /api/hospitals`: Regional trauma center live bed capacities.
- `GET /api/hospitals/summary`: Aggregated regional ICU/general bed capacity, occupancy %, and status counts.
- `GET /api/hospitals/recommend`: Non-diversion hospital recommender ranked by ETA and bed availability.
- `POST /api/hospitals/reserve`: Transactional bed reservations with collision-safe IDs.
- `POST /api/hospitals/handoffs` & `GET /api/hospitals/{id}/handoffs`: Clinical patient handover logging and history.
- `GET /api/hospitals/{id}/bed-inventory` & `POST /api/hospitals/{id}/bed-inventory`: Room/bay-level bed inventory tracking.
- `PATCH /api/hospitals/{id}/blood-bank`: Live blood bank stock update with WebSocket broadcast.
- `GET /api/notifications` & `GET /api/notifications/unread-count`: Persistent role-scoped alert feed and unread count.
- `POST /api/notifications`, `POST /api/notifications/{id}/read`, `POST /api/notifications/read-all`: Create and acknowledge alerts.
- `GET /api/analytics/kpis`: Live KPIs (including response time computed from dispatch timestamps).
- `GET /api/analytics/summary`: Severity/category/status breakdown, live vehicle utilization, and ICU occupancy.
- `GET /api/analytics/trends`: Daily incident counts and severity breakdown (`days=1..90`).
- `GET /api/analytics/hotspots`: Spatial grid clustering for accident hotspot density.
- `GET /api/analytics/sla-compliance`: Golden-hour SLA compliance report by severity.
- `GET /api/analytics/fleet-performance`: Per-vehicle dispatch volume, response time, and distance leaderboard.
- `GET /api/analytics/export/csv`: Downloadable CSV incident export (optional `status` and `severity` query filters).
- `GET /api/analytics/export/json`: Structured JSON incident export (optional `status` and `severity` query filters).
- `GET /api/analytics/audit-logs`: Immutable system audit log viewer (admin/operator only).
- `POST /api/ai/analyze`: On-demand AI triage analysis with live confidence scores and input validation.
- `POST /api/ai/batch-analyze`: Batch AI triage for up to 25 incident statements.
- `GET /api/ai/rubric`: Triage severity tiers, fire keywords, and default SLA thresholds.
- `POST /api/routing/route`: Dijkstra path computation on municipal graph with GPS bounds checks and haversine distance.
- `GET /api/routing/nearest-hospital`: Locate nearest trauma center to given GPS coordinates.
- `GET /api/routing/compare-hospitals`: Multi-hospital road-network route and ETA comparison.
- `POST /api/mesh/simulate`: V2X 24-byte BLE packet simulation with CRC-32 checksum and validated hop/urgency bounds.
- `GET /api/mesh/nodes`, `POST /api/mesh/nodes`, `PATCH /api/mesh/nodes/{node_id}/status`: V2X mesh node registry and status control.
- `GET /api/mesh/summary`: Mesh network health, node counts, average latency, and delivery ratio.
- `GET /api/mesh/logs`: Recent V2X relay logs (`limit=1..200`).
- `GET /api/mesh/failures`: Relay logs with non-`DELIVERED` final status.
- `PATCH /api/mesh/nodes/{node_id}/firmware` & `DELETE /api/mesh/nodes/{node_id}`: Node firmware updates and offline node removal.
- `GET /api/drivers`, `POST /api/drivers`, `GET /api/drivers/summary`: Driver roster, registration, and duty status summary.
- `PATCH /api/drivers/{id}/duty`, `POST /api/drivers/{id}/assign-vehicle`, `POST /api/drivers/{id}/unassign-vehicle`, `GET /api/drivers/{id}/stats`: Driver lifecycle and performance.
- `GET /api/dispatches`, `GET /api/dispatches/active`, `GET /api/dispatches/summary`, `GET /api/dispatches/{id}`: Dispatch board and turnaround metrics.
- `PATCH /api/dispatches/{id}/eta`, `PATCH /api/dispatches/{id}/hospital`, `POST /api/dispatches/{id}/notes`, `GET /api/dispatches/{id}/timeline`: Live dispatch adjustments and timeline.
- `GET /api/evidence`, `GET /api/evidence/summary`, `GET /api/evidence/{id}`, `PATCH /api/evidence/{id}/tags`, `DELETE /api/evidence/{id}`: Evidence catalog, tag curation, and cleanup.
- `POST /api/corridors/plan`, `GET /api/corridors`, `GET /api/corridors/summary`, `POST /api/corridors/{id}/activate`, `POST /api/corridors/{id}/release`, `GET /api/corridors/intersections/{node_id}`: Green corridor signal preemption planner.
- `GET /api/zones`, `GET /api/zones/summary`, `GET /api/zones/locate`, `GET /api/zones/{zone_id}`, `GET /api/zones/{zone_id}/coverage`: Delhi NCR response zones and coverage readiness.
- `GET /api/contacts`, `GET /api/contacts/categories`, `POST /api/contacts`, `DELETE /api/contacts/{id}`: Regional emergency helpline directory.
- `GET /api/system/live`, `GET /api/system/ready`, `GET /api/system/db-stats`, `GET /api/system/info`, `GET /api/system/thresholds`, `PATCH /api/system/thresholds`: Diagnostics probes, DB stats, and alert thresholds.
- `GET /api/audit/entity/{target_entity}`, `GET /api/audit/stats`, `GET /api/audit/export/csv`: Dedicated audit trail lookup, stats, and CSV export.
- Extended endpoints: `PATCH /api/incidents/{id}/witness`, `POST /api/incidents/{id}/reopen`, `GET /api/incidents/by-landmark`, `POST /api/incidents/bulk-status`, `GET /api/incidents/stats`, `POST /api/vehicles/{id}/refuel`, `GET /api/vehicles/{id}/dispatches`, `GET /api/vehicles/alerts/low-fuel`, `GET /api/hospitals/alerts`, `GET /api/hospitals/reservations/search`, `PATCH /api/hospitals/{id}/bed-inventory/{bed_id}`, `GET /api/notifications/stats`, `DELETE /api/notifications/{id}`, `GET /api/analytics/hourly`, `GET /api/analytics/matrix`, `GET /api/analytics/impact`, `GET /api/analytics/vehicle-types`, `GET /api/routing/graph-stats`, `GET /api/routing/node-lookup`, `GET /api/routing/speed-profiles`, `POST /api/ai/hazards`, `GET /api/ai/units`, `GET /api/auth/verify`, `GET /api/auth/roles-summary`, `POST /api/auth/check-password-strength`.
- `WS /ws/telemetry`: Bi-directional real-time event broadcasting.

---

## 📄 Project Documentation

- Synopsis reports and generator scripts are archived under [`docs/`](./docs/).
