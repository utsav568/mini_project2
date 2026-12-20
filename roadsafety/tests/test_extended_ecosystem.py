"""
roadsafety/tests/test_extended_ecosystem.py
===========================================
Isolated unit tests (in-memory SQLite) covering the 8 new routers (drivers,
dispatches, evidence, corridors, zones, contacts, system, audit) and extended
endpoints across incidents, vehicles, hospitals, notifications, analytics,
mesh, routing, AI, and auth.
"""

import csv
import io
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
    AuditLog,
    BedReservation,
    Dispatch,
    Hospital,
    HospitalBed,
    Incident,
    IncidentEvidence,
    Notification,
    User,
    V2XMeshNode,
    V2XRelayLog,
    Vehicle,
)
from backend.routers import (
    ai,
    analytics,
    audit,
    auth,
    contacts,
    corridors,
    dispatches,
    drivers,
    evidence,
    hospitals,
    incidents,
    mesh,
    notifications,
    routing,
    system,
    vehicles,
    zones,
)
from backend.security import hash_password


def run_coro(coro):
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


async def _noop_broadcast(*args, **kwargs):
    return None


class ExtendedEcosystemTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = SessionLocal()

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.admin = User(
            id=1, username="admin_e", password_hash=hash_password("admin123"),
            full_name="Admin E", role="SUPER_ADMIN", is_active=True,
        )
        self.driver_user = User(
            id=2, username="drv_e", password_hash=hash_password("drv12345"),
            full_name="Driver E", role="AMBULANCE_DRIVER", is_active=True,
        )
        self.h1 = Hospital(
            id=1, name="AIIMS E", category="Level-1", address="Ring Road",
            latitude=28.5672, longitude=77.2100, total_icu_beds=10, available_icu_beds=1,
            total_general_beds=20, available_general_beds=10, emergency_hotline="1000", status="Operational",
        )
        self.h2 = Hospital(
            id=2, name="Max E", category="Level-1", address="Saket",
            latitude=28.5282, longitude=77.2115, total_icu_beds=10, available_icu_beds=7,
            total_general_beds=20, available_general_beds=12, emergency_hotline="2000", status="Operational",
        )
        self.v1 = Vehicle(
            id=1, callsign="AMB-E1", vehicle_type="ambulance", label="Amb E1",
            station_base="AIIMS", current_lat=28.5672, current_lon=77.2100,
            crew_lead="Lead 1", fuel_level_pct=15, status="Available",
        )
        self.inc1 = Incident(
            incident_id="INC-E-001", witness_name="A", witness_phone="111",
            witness_statement="Fire crash on ring road", category="Fire/Explosion",
            severity="Critical", latitude=28.5675, longitude=77.2102,
            landmark="AIIMS Flyover", status="Resolved", urgency_index=9.0,
            casualties_count=2, vehicles_involved=3, created_at=now - timedelta(minutes=20),
        )
        self.dsp1 = Dispatch(
            dispatch_id="DSP-E-001", incident_id="INC-E-001", vehicle_id=1,
            assigned_by="admin_e", status="En Route", route_distance_km=4.2,
            eta_min=6.5, destination_hospital_id=1,
            assigned_at=now - timedelta(minutes=8), on_scene_at=now - timedelta(minutes=2),
        )
        self.db.add_all([self.admin, self.driver_user, self.h1, self.h2, self.v1, self.inc1, self.dsp1])
        self.db.commit()

        corridors._corridors_store.clear()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_drivers_router(self):
        drv = drivers.register_driver(
            drivers.DriverCreate(
                user_id=2, full_name="Driver E", badge_number="DRV-01",
                phone="9990001111", assigned_vehicle_id=1,
            ),
            db=self.db,
            admin=self.admin,
        )
        self.assertEqual(drv["badge_number"], "DRV-01")
        drivers.update_driver_duty(drv["id"], drivers.DriverDutyUpdate(duty_status="Busy"), db=self.db, user=self.admin)
        drivers.unassign_vehicle_from_driver(drv["id"], db=self.db, admin=self.admin)
        drivers.assign_vehicle_to_driver(
            drv["id"], drivers.DriverAssignVehicle(vehicle_id=1), db=self.db, admin=self.admin
        )
        stats = drivers.get_driver_stats(drv["id"], db=self.db)
        self.assertEqual(stats["total_dispatches"], 0)
        summary = drivers.get_drivers_summary(db=self.db)
        self.assertEqual(summary["total_drivers"], 1)
        self.assertEqual(summary["assigned_to_vehicle"], 1)

    def test_dispatches_router(self):
        listing = dispatches.list_dispatches(status=None, incident_id=None, limit=10, offset=0, db=self.db)
        self.assertEqual(listing["count"], 1)
        active = dispatches.get_active_dispatches(db=self.db)
        self.assertEqual(active["count"], 1)
        detail = dispatches.get_dispatch_detail("DSP-E-001", db=self.db)
        self.assertEqual(detail["vehicle_callsign"], "AMB-E1")

        dispatches.update_dispatch_eta("DSP-E-001", dispatches.DispatchETAUpdate(eta_min=4.5), db=self.db, user=self.admin)
        dispatches.reassign_dispatch_hospital(
            "DSP-E-001", dispatches.DispatchHospitalUpdate(destination_hospital_id=2), db=self.db, user=self.admin
        )
        noted = dispatches.append_dispatch_note(
            "DSP-E-001", dispatches.DispatchNoteAppend(note="Patient stabilized"), db=self.db, user=self.admin
        )
        self.assertIn("Patient stabilized", noted["dispatch_notes"])
        tl = dispatches.get_dispatch_timeline("DSP-E-001", db=self.db)
        self.assertEqual(len(tl["timeline"]), 5)
        summ = dispatches.get_dispatch_summary(db=self.db)
        self.assertEqual(summ["active_dispatches"], 1)

    def test_evidence_router(self):
        ev = IncidentEvidence(
            incident_id="INC-E-001", file_name="test.jpg", file_path="",
            evidence_type="photo", visual_tags='["smoke"]',
        )
        self.db.add(ev)
        self.db.commit()
        self.db.refresh(ev)

        self.assertEqual(evidence.list_evidence(incident_id="INC-E-001", evidence_type="photo", limit=10, db=self.db)["count"], 1)
        self.assertEqual(evidence.get_evidence_summary(db=self.db)["tagged_items"], 1)
        upd = evidence.update_evidence_tags(ev.id, evidence.EvidenceTagsUpdate(visual_tags=["fire", "smoke"]), db=self.db, user=self.admin)
        self.assertEqual(len(upd["evidence"]["visual_tags"]), 2)
        deleted = evidence.delete_evidence(ev.id, db=self.db, admin=self.admin)
        self.assertTrue(deleted["success"])

    def test_corridors_and_zones_routers(self):
        plan = corridors.plan_green_corridor(
            corridors.CorridorPlanRequest(
                incident_id="INC-E-001", source_lat=28.6315, source_lon=77.2167,
                dest_lat=28.5672, dest_lon=77.2100,
            ),
            user=self.admin,
        )
        with patch.object(corridors.ws_manager, "broadcast", side_effect=_noop_broadcast):
            run_coro(corridors.activate_green_corridor(plan["corridor_id"], user=self.admin))
            node_id = plan["signals"][0]["node_id"]
            self.assertTrue(corridors.check_intersection_preemption(node_id)["is_preempted"])
            self.assertEqual(corridors.get_corridors_summary()["by_status"]["Active"], 1)
            run_coro(corridors.release_green_corridor(plan["corridor_id"], user=self.admin))
            self.assertFalse(corridors.check_intersection_preemption(node_id)["is_preempted"])

        self.assertEqual(zones.list_zones()["count"], 4)
        loc = zones.locate_zone(latitude=28.5672, longitude=77.2100)
        self.assertTrue(loc["inside_any_zone"])
        cov = zones.get_zone_coverage("SOUTH", db=self.db)
        self.assertGreaterEqual(cov["hospitals_in_zone"], 1)
        self.assertEqual(zones.get_zones_summary(db=self.db)["total_zones"], 4)

    def test_contacts_system_and_audit_routers(self):
        added = contacts.add_contact(
            contacts.ContactCreate(name="Test Desk", number="1999", category="Support"),
            admin=self.admin,
        )
        self.assertEqual(contacts.list_contacts(category="Support", region=None)["count"], 1)
        contacts.delete_contact(added["id"], admin=self.admin)

        self.assertEqual(system.liveness_probe()["status"], "alive")
        self.assertEqual(system.readiness_probe(db=self.db)["status"], "ready")
        self.assertGreaterEqual(system.get_database_stats(db=self.db)["total_tables"], 18)
        updated_t = system.update_alert_thresholds(system.AlertThresholdsUpdate(low_fuel_pct=30), admin=self.admin)
        self.assertEqual(updated_t["thresholds"]["low_fuel_pct"], 30)

        self.db.add(AuditLog(username="admin_e", role="SUPER_ADMIN", action="TEST_ACT", target_entity="INC-E-001"))
        self.db.commit()
        ent = audit.get_entity_audit_history("INC-E-001", limit=10, db=self.db, user=self.admin)
        self.assertEqual(ent["count"], 1)
        self.assertGreaterEqual(audit.get_audit_stats(db=self.db, user=self.admin)["total_entries"], 1)
        csv_resp = audit.export_audit_csv(action="TEST_ACT", db=self.db, user=self.admin)
        rows = list(csv.reader(io.StringIO(csv_resp.body.decode("utf-8"))))
        self.assertEqual(len(rows), 2)

    def test_existing_router_extensions(self):
        # incidents
        incidents.update_incident_witness(
            "INC-E-001", incidents.IncidentWitnessUpdate(witness_name="Vikram"), db=self.db, user=self.admin
        )
        with patch.object(incidents.ws_manager, "broadcast", side_effect=_noop_broadcast):
            reopened = run_coro(incidents.reopen_incident("INC-E-001", incidents.IncidentReopenRequest(reason="Follow-up"), db=self.db, user=self.admin))
        self.assertEqual(reopened["status"], "Verified")
        self.assertEqual(incidents.get_incidents_by_landmark(limit=10, db=self.db)["count"], 1)
        bulk = incidents.bulk_update_incident_status(
            incidents.BulkIncidentStatusUpdate(incident_ids=["INC-E-001", "NOPE"], status="On Scene"),
            db=self.db, user=self.admin,
        )
        self.assertEqual(bulk["updated_count"], 1)
        self.assertEqual(incidents.get_incident_stats(db=self.db)["total"], 1)

        # vehicles
        self.assertEqual(vehicles.get_low_fuel_alerts(threshold_pct=20, db=self.db)["count"], 1)
        ref = vehicles.refuel_vehicle(1, vehicles.VehicleRefuelRequest(fuel_level_pct=100), db=self.db, user=self.admin)
        self.assertEqual(ref["fuel_level_pct"], 100)
        self.assertEqual(vehicles.get_vehicle_dispatches(1, limit=10, db=self.db)["count"], 1)

        # hospitals
        self.assertEqual(hospitals.get_hospital_alerts(low_icu_threshold=2, db=self.db)["count"], 1)
        bed = HospitalBed(hospital_id=1, bed_number="ICU-1", bed_type="ICU", is_occupied=False)
        self.db.add(bed)
        self.db.add(BedReservation(
            reservation_id="RES-E-1", hospital_id=1, incident_id="INC-E-001",
            patient_identifier="P1", bed_type="ICU", reserved_by="admin_e",
        ))
        self.db.commit()
        self.db.refresh(bed)
        self.assertTrue(hospitals.update_bed_occupancy(1, bed.id, hospitals.HospitalBedToggle(is_occupied=True), db=self.db, user=self.admin)["is_occupied"])
        self.assertEqual(hospitals.search_bed_reservations(status="Pending", bed_type="ICU", incident_id=None, limit=10, db=self.db)["count"], 1)

        # notifications
        n = Notification(recipient_role="All", event_type="ALERT", title="T", message="M", is_read=False)
        self.db.add(n)
        self.db.commit()
        self.db.refresh(n)
        self.assertEqual(notifications.get_notification_stats(db=self.db)["unread"], 1)
        self.assertTrue(notifications.delete_notification(n.id, db=self.db, user=self.admin)["success"])

        # analytics
        self.assertIsNotNone(analytics.get_hourly_distribution(db=self.db)["peak_hour"])
        self.assertEqual(analytics.get_category_severity_matrix(db=self.db)["categories"], 1)
        self.assertEqual(analytics.get_incident_impact_summary(db=self.db)["total_casualties"], 2)
        self.assertEqual(analytics.get_vehicle_type_utilization(db=self.db)["count"], 1)

        # mesh
        node = V2XMeshNode(node_id="RSU-E1", node_type="RSU", label="Node", lat=28.56, lon=77.21, status="Offline")
        self.db.add(node)
        self.db.add(V2XRelayLog(total_hops=2, hops_completed=1, delivery_ratio=0.5, total_latency_ms=50.0, raw_payload_hex="FF", final_status="FAILED"))
        self.db.commit()
        mesh.update_mesh_node_firmware("RSU-E1", mesh.MeshNodeFirmwareUpdate(firmware_version="v3.0"), db=self.db, user=self.admin)
        self.assertEqual(mesh.list_relay_failures(limit=10, db=self.db)["count"], 1)
        self.assertTrue(mesh.delete_mesh_node("RSU-E1", db=self.db, admin=self.admin)["success"])

        # routing, ai, auth
        self.assertGreater(routing.get_graph_stats()["nodes_count"], 0)
        self.assertIsInstance(routing.lookup_nearest_node(latitude=28.5672, longitude=77.2100)["node_id"], int)
        self.assertGreaterEqual(len(routing.get_vehicle_speed_profiles()["profiles"]), 5)
        haz = ai.extract_hazards(ai.HazardExtractRequest(text="Car overturned with thick smoke and driver trapped"))
        self.assertTrue(haz["high_risk"])
        self.assertGreaterEqual(len(ai.list_recommended_unit_types()["units"]), 5)
        self.assertTrue(auth.verify_token(user=self.admin)["valid"])
        self.assertEqual(auth.get_roles_summary(db=self.db, admin=self.admin)["total_users"], 2)
        self.assertEqual(auth.check_password_strength(auth.PasswordStrengthCheck(password="Str0ng!Pass"))["strength"], "Strong")


if __name__ == "__main__":
    unittest.main()
