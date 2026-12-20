"""
roadsafety/tests/test_extra_features.py
=======================================
Isolated unit tests (in-memory SQLite) covering notifications, incident history/
nearby/priority-queue/override, vehicle nearest/summary/history/status, hospital
handoffs/recommender/bed-inventory/blood-bank, auth password/profile/toggle,
analytics hotspots/SLA/fleet-performance, mesh node management/summary, routing
hospital comparison, and AI batch triage/rubric.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROADSOS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROADSOS_DIR not in sys.path:
    sys.path.insert(0, ROADSOS_DIR)

from backend.database import Base
from backend.models import (
    BedReservation,
    Dispatch,
    Hospital,
    Incident,
    IncidentHistory,
    User,
    V2XMeshNode,
    V2XRelayLog,
    Vehicle,
    VehicleLocation,
)
from backend.routers import (
    ai,
    analytics,
    auth,
    hospitals,
    incidents,
    mesh,
    notifications,
    routing,
    vehicles,
)
from backend.schemas import AIAnalyzeRequest, PatientHandoverCreate
from backend.security import hash_password, verify_password


def run_coro(coro):
    """Run a coroutine without creating an OS loopback event loop."""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


async def _noop_broadcast(*args, **kwargs):
    return None


class ExtraFeaturesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = SessionLocal()

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.admin = User(
            id=1,
            username="admin_x",
            password_hash=hash_password("secret123"),
            full_name="Admin Extra",
            role="SUPER_ADMIN",
            phone="+91-99999-00001",
            is_active=True,
        )
        self.citizen = User(
            id=2,
            username="citizen_x",
            password_hash=hash_password("citizen123"),
            full_name="Citizen Extra",
            role="CITIZEN",
            phone="+91-99999-00002",
            is_active=True,
        )
        self.h1 = Hospital(
            id=1,
            name="AIIMS Trauma X",
            category="Level-1",
            address="Ring Road",
            latitude=28.5672,
            longitude=77.2100,
            total_icu_beds=10,
            available_icu_beds=6,
            total_general_beds=30,
            available_general_beds=15,
            emergency_hotline="+91-11-1000",
            status="Operational",
        )
        self.h2 = Hospital(
            id=2,
            name="Diverted Hospital",
            category="Level-2",
            address="South Delhi",
            latitude=28.5680,
            longitude=77.2110,
            total_icu_beds=10,
            available_icu_beds=8,
            total_general_beds=20,
            available_general_beds=10,
            emergency_hotline="+91-11-2000",
            status="Diversion",
        )
        self.v1 = Vehicle(
            id=1,
            callsign="AMB-X1",
            vehicle_type="ambulance",
            label="Amb X1",
            station_base="Base CP",
            current_lat=28.6315,
            current_lon=77.2167,
            crew_lead="Lead 1",
            fuel_level_pct=90,
            status="Available",
        )
        self.v2 = Vehicle(
            id=2,
            callsign="FIRE-X1",
            vehicle_type="fire_engine",
            label="Fire X1",
            station_base="Base AIIMS",
            current_lat=28.5675,
            current_lon=77.2105,
            crew_lead="Lead 2",
            fuel_level_pct=18,
            status="Available",
        )
        self.inc1 = Incident(
            incident_id="INC-X-001",
            witness_name="Ravi",
            witness_phone="9800000001",
            witness_statement="Severe highway crash",
            category="Road Collision",
            severity="Critical",
            latitude=28.5670,
            longitude=77.2100,
            landmark="AIIMS Flyover",
            status="Verified",
            urgency_index=9.0,
            golden_hour_sla_min=8.0,
            created_at=now - timedelta(minutes=12),
        )
        self.inc2 = Incident(
            incident_id="INC-X-002",
            witness_name="Neha",
            witness_phone="9800000002",
            witness_statement="Minor scrape near junction",
            category="Minor Crash",
            severity="Minor",
            latitude=28.5680,
            longitude=77.2105,
            landmark="Ring Road West",
            status="Reported",
            urgency_index=3.0,
            golden_hour_sla_min=20.0,
            created_at=now - timedelta(minutes=2),
        )
        self.inc3 = Incident(
            incident_id="INC-X-003",
            witness_name="Suresh",
            witness_phone="9800000003",
            witness_statement="Far away resolved incident",
            category="Road Collision",
            severity="Moderate",
            latitude=28.7500,
            longitude=77.4500,
            landmark="Outskirts",
            status="Resolved",
            urgency_index=5.0,
            golden_hour_sla_min=15.0,
            created_at=now - timedelta(hours=1),
        )
        self.db.add_all([
            self.admin, self.citizen, self.h1, self.h2,
            self.v1, self.v2, self.inc1, self.inc2, self.inc3,
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_notifications_lifecycle(self):
        with patch.object(notifications.ws_manager, "broadcast", side_effect=_noop_broadcast):
            created = run_coro(
                notifications.create_notification(
                    notifications.NotificationCreate(
                        recipient_role="AMBULANCE_DRIVER",
                        event_type="dispatch_alert",
                        title="Urgent Dispatch",
                        message="Proceed to AIIMS Flyover",
                        incident_id="INC-X-001",
                    ),
                    db=self.db,
                    user=self.admin,
                )
            )
            self.assertEqual(created["event_type"], "DISPATCH_ALERT")
            unread = notifications.get_unread_count(role="AMBULANCE_DRIVER", recipient_id=None, db=self.db)
            self.assertEqual(unread["unread_count"], 1)

            listing = notifications.list_notifications(
                role="AMBULANCE_DRIVER", recipient_id=None, unread_only=True, limit=10, db=self.db
            )
            self.assertEqual(listing["count"], 1)

            notifications.mark_notification_read(created["id"], db=self.db, user=self.citizen)
            unread_after = notifications.get_unread_count(role="AMBULANCE_DRIVER", recipient_id=None, db=self.db)
            self.assertEqual(unread_after["unread_count"], 0)

            run_coro(
                notifications.create_notification(
                    notifications.NotificationCreate(
                        recipient_role="All",
                        event_type="system_notice",
                        title="Shift Change",
                        message="Handover at 23:00",
                    ),
                    db=self.db,
                    user=self.admin,
                )
            )
            res = notifications.mark_all_notifications_read(role="CITIZEN", db=self.db, user=self.citizen)
            self.assertEqual(res["marked_read"], 1)

    def test_incidents_nearby_priority_history_and_override(self):
        nearby = incidents.get_nearby_incidents(
            latitude=28.5672, longitude=77.2100, radius_km=1.0, active_only=True, db=self.db
        )
        self.assertEqual(nearby["count"], 2)
        self.assertEqual(nearby["incidents"][0]["incident_id"], "INC-X-001")

        with self.assertRaises(HTTPException) as bad_gps:
            incidents.get_nearby_incidents(latitude=95.0, longitude=77.2, radius_km=2.0, active_only=True, db=self.db)
        self.assertEqual(bad_gps.exception.status_code, 400)

        queue = incidents.get_priority_queue(limit=10, db=self.db)
        self.assertEqual(queue["count"], 2)
        self.assertEqual(queue["queue"][0]["incident_id"], "INC-X-001")
        self.assertEqual(queue["queue"][0]["sla_status"], "Breached")
        self.assertEqual(queue["breached_count"], 1)

        with patch.object(incidents.ws_manager, "broadcast", side_effect=_noop_broadcast):
            updated = run_coro(
                incidents.override_incident_priority(
                    "INC-X-002",
                    incidents.IncidentPriorityOverride(severity="Severe", urgency_index=7.5, golden_hour_sla_min=10.0),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(updated["severity"], "Severe")
        self.assertEqual(updated["urgency_index"], 7.5)

        hist = incidents.get_incident_history("INC-X-002", db=self.db)
        self.assertEqual(hist["count"], 1)
        self.assertIn("severity", hist["history"][0]["notes"])

    def test_vehicles_nearest_summary_history_and_status(self):
        nearest = vehicles.get_nearest_vehicles(
            latitude=28.5672, longitude=77.2100, vehicle_type=None, limit=5, db=self.db
        )
        self.assertEqual(nearest["count"], 2)
        self.assertEqual(nearest["recommendations"][0]["callsign"], "FIRE-X1")

        amb_only = vehicles.get_nearest_vehicles(
            latitude=28.5672, longitude=77.2100, vehicle_type="ambulance", limit=5, db=self.db
        )
        self.assertEqual(amb_only["count"], 1)
        self.assertEqual(amb_only["recommendations"][0]["callsign"], "AMB-X1")

        summary = vehicles.get_fleet_summary(db=self.db)
        self.assertEqual(summary["total_vehicles"], 2)
        self.assertEqual(len(summary["low_fuel_alerts"]), 1)
        self.assertEqual(summary["low_fuel_alerts"][0]["callsign"], "FIRE-X1")

        self.db.add(VehicleLocation(vehicle_id=1, latitude=28.63, longitude=77.21, speed_kmh=50.0, heading_deg=180.0))
        self.db.commit()
        trail = vehicles.get_vehicle_location_history(1, limit=10, db=self.db)
        self.assertEqual(trail["count"], 1)

        with patch.object(vehicles.ws_manager, "broadcast", side_effect=_noop_broadcast):
            upd = run_coro(
                vehicles.update_vehicle_status(
                    2,
                    vehicles.VehicleStatusUpdate(status="Out of Service", fuel_level_pct=15),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(upd["status"], "Out of Service")

        self.v1.active_incident_id = "INC-X-001"
        self.db.commit()
        with self.assertRaises(HTTPException) as guard_ctx:
            run_coro(
                vehicles.update_vehicle_status(
                    1,
                    vehicles.VehicleStatusUpdate(status="Out of Service"),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(guard_ctx.exception.status_code, 400)

    def test_hospitals_recommend_handoffs_inventory_and_blood_bank(self):
        rec = hospitals.recommend_hospitals(
            latitude=28.5675, longitude=77.2102, bed_type="ICU", limit=5, db=self.db
        )
        # Diversion hospital must be excluded
        self.assertEqual(rec["count"], 1)
        self.assertEqual(rec["recommendations"][0]["hospital_id"], 1)

        res = BedReservation(
            reservation_id="RES-X-1",
            hospital_id=1,
            incident_id="INC-X-001",
            patient_identifier="PAT-X1",
            bed_type="ICU",
            reserved_by="admin_x",
            patient_handover_status="Pending Arrival",
            status="Accepted",
        )
        self.db.add(res)
        self.db.commit()

        with patch.object(hospitals.ws_manager, "broadcast", side_effect=_noop_broadcast):
            handoff = run_coro(
                hospitals.record_patient_handoff(
                    PatientHandoverCreate(
                        reservation_id="RES-X-1",
                        patient_condition="Stable",
                        receiving_doctor="Dr. Mehta",
                        handover_notes="Vitals normal",
                    ),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(handoff["receiving_doctor"], "Dr. Mehta")
        handoffs = hospitals.list_hospital_handoffs(1, db=self.db)
        self.assertEqual(handoffs["count"], 1)

        bed = hospitals.add_bed_to_inventory(
            1,
            hospitals.HospitalBedItemCreate(bed_number="ICU-101", bed_type="ICU"),
            db=self.db,
            user=self.admin,
        )
        self.assertEqual(bed["bed_number"], "ICU-101")
        inv = hospitals.get_bed_inventory(1, bed_type="ICU", available_only=True, db=self.db)
        self.assertEqual(inv["count"], 1)

        with patch.object(hospitals.ws_manager, "broadcast", side_effect=_noop_broadcast):
            bb = run_coro(
                hospitals.update_blood_bank_status(
                    1,
                    hospitals.HospitalBloodBankUpdate(blood_bank_status="O-ve: 10 units"),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(bb["blood_bank_status"], "O-ve: 10 units")

    def test_auth_password_profile_and_user_toggle(self):
        with self.assertRaises(HTTPException) as bad_pw:
            auth.change_password(
                auth.PasswordChangeRequest(current_password="wrong", new_password="newpassword123"),
                db=self.db,
                user=self.citizen,
            )
        self.assertEqual(bad_pw.exception.status_code, 400)

        auth.change_password(
            auth.PasswordChangeRequest(current_password="citizen123", new_password="newpassword123"),
            db=self.db,
            user=self.citizen,
        )
        self.assertTrue(verify_password("newpassword123", self.citizen.password_hash))

        prof = auth.update_citizen_profile(
            auth.CitizenProfileUpdate(emergency_contact="+91-98111-00000", language_preference="hi"),
            db=self.db,
            user=self.citizen,
        )
        self.assertEqual(prof["language_preference"], "hi")
        fetched = auth.get_citizen_profile(db=self.db, user=self.citizen)
        self.assertEqual(fetched["emergency_contact"], "+91-98111-00000")

        with self.assertRaises(HTTPException) as self_deact:
            auth.set_user_active_status(
                self.admin.id, auth.UserActiveToggle(is_active=False), db=self.db, admin=self.admin
            )
        self.assertEqual(self_deact.exception.status_code, 400)

        toggled = auth.set_user_active_status(
            self.citizen.id, auth.UserActiveToggle(is_active=False), db=self.db, admin=self.admin
        )
        self.assertFalse(toggled["is_active"])

    def test_analytics_hotspots_sla_and_fleet_performance(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.db.add_all([
            Dispatch(
                dispatch_id="DSP-X-1",
                incident_id="INC-X-001",
                vehicle_id=1,
                assigned_by="admin_x",
                status="Completed",
                route_distance_km=4.5,
                assigned_at=now - timedelta(minutes=6),
                on_scene_at=now,
            ),
            Dispatch(
                dispatch_id="DSP-X-2",
                incident_id="INC-X-001",
                vehicle_id=2,
                assigned_by="admin_x",
                status="Completed",
                route_distance_km=3.0,
                assigned_at=now - timedelta(minutes=15),
                on_scene_at=now,
            ),
        ])
        self.db.commit()

        hotspots = analytics.get_incident_hotspots(precision=2, active_only=True, limit=10, db=self.db)
        self.assertEqual(hotspots["total_clusters"], 1)
        self.assertEqual(hotspots["hotspots"][0]["incident_count"], 2)

        sla = analytics.get_sla_compliance(db=self.db)
        self.assertEqual(sla["evaluated_dispatches"], 2)
        self.assertEqual(sla["on_time_count"], 1)
        self.assertEqual(sla["breached_count"], 1)
        self.assertEqual(sla["overall_compliance_pct"], 50.0)

        perf = analytics.get_fleet_performance(db=self.db)
        self.assertEqual(perf["count"], 2)
        self.assertEqual(perf["fleet"][0]["callsign"], "AMB-X1")
        self.assertAlmostEqual(perf["fleet"][0]["total_distance_km"], 4.5, places=1)

    def test_mesh_nodes_summary_routing_compare_and_ai_batch(self):
        node = mesh.register_mesh_node(
            mesh.MeshNodeCreate(node_id="rsu-99", node_type="RSU", label="NH48 Node", lat=28.56, lon=77.21),
            db=self.db,
            user=self.admin,
        )
        self.assertEqual(node["node_id"], "RSU-99")
        mesh.update_mesh_node_status(
            "RSU-99", mesh.MeshNodeStatusUpdate(status="Degraded"), db=self.db, user=self.admin
        )
        self.db.add(V2XRelayLog(total_hops=3, hops_completed=3, delivery_ratio=1.0, total_latency_ms=42.0, raw_payload_hex="AABB"))
        self.db.commit()
        msum = mesh.get_mesh_summary(db=self.db)
        self.assertEqual(msum["total_nodes"], 1)
        self.assertEqual(msum["total_transmissions"], 1)
        self.assertAlmostEqual(msum["avg_latency_ms"], 42.0, places=1)

        cmp_res = routing.compare_hospital_routes(
            latitude=28.6315, longitude=77.2167, vehicle_type="ambulance", include_diversion=False, db=self.db
        )
        self.assertEqual(cmp_res["count"], 1)
        self.assertEqual(cmp_res["options"][0]["hospital_id"], 1)

        rubric = ai.get_triage_rubric()
        self.assertEqual(rubric["max_batch_size"], 25)
        batch = ai.batch_analyze_incidents(
            ai.AIBatchAnalyzeRequest(items=[
                AIAnalyzeRequest(text="Car engulfed in flames after blast, 3 injured"),
                AIAnalyzeRequest(text="Minor bumper scratch in slow traffic"),
            ])
        )
        self.assertEqual(batch["count"], 2)
        self.assertGreaterEqual(batch["high_priority_count"], 1)


if __name__ == "__main__":
    unittest.main()
