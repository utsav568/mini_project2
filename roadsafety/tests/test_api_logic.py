"""
roadsafety/tests/test_api_logic.py
==================================
Isolated unit tests for RoadSoS backend routers using an in-memory SQLite database.
Verifies analytics live calculations, exports, audit logs, hospital reservation
safety guards, auth registration hardening, and /api/health diagnostics.
"""

import csv
import io
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROADSOS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROADSOS_DIR not in sys.path:
    sys.path.insert(0, ROADSOS_DIR)

from backend.database import Base
from backend.models import AuditLog, BedReservation, Dispatch, Hospital, Incident, User, Vehicle
from backend.routers import analytics, auth, hospitals
from backend import main as backend_main
from backend.schemas import BedReservationAction, UserCreate


def run_coro(coro):
    """Run a coroutine without creating an OS loopback event loop."""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


async def _noop_broadcast(*args, **kwargs):
    return None


def make_test_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, TestingSession


def seed_sample_data(db):
    hosp = Hospital(
        id=1,
        name="AIIMS Test Trauma",
        category="Level-1",
        address="Ring Road",
        latitude=28.5672,
        longitude=77.2100,
        total_icu_beds=10,
        available_icu_beds=4,
        total_general_beds=20,
        available_general_beds=10,
        emergency_hotline="+91-11-0000-0000",
        status="Operational",
    )
    veh1 = Vehicle(
        id=1,
        callsign="AMB-1",
        vehicle_type="ambulance",
        label="Amb 1",
        station_base="Base A",
        current_lat=28.61,
        current_lon=77.21,
        crew_lead="Lead 1",
        status="En Route",
    )
    veh2 = Vehicle(
        id=2,
        callsign="AMB-2",
        vehicle_type="ambulance",
        label="Amb 2",
        station_base="Base A",
        current_lat=28.62,
        current_lon=77.22,
        crew_lead="Lead 2",
        status="Available",
    )
    veh3 = Vehicle(
        id=3,
        callsign="AMB-3",
        vehicle_type="ambulance",
        label="Amb 3",
        station_base="Base B",
        current_lat=28.63,
        current_lon=77.23,
        crew_lead="Lead 3",
        status="Available",
    )
    veh4 = Vehicle(
        id=4,
        callsign="AMB-4",
        vehicle_type="ambulance",
        label="Amb 4",
        station_base="Base B",
        current_lat=28.64,
        current_lon=77.24,
        crew_lead="Lead 4",
        status="Assigned",
    )
    inc1 = Incident(
        incident_id="INC-T-001",
        witness_name="Alice",
        witness_phone="9999999991",
        witness_statement="Collision on ring road",
        category="Collision",
        severity="Critical",
        latitude=28.56,
        longitude=77.21,
        landmark="Node A",
        status="Verified",
        urgency_index=8.5,
        reported_by="citizen_public",
    )
    inc2 = Incident(
        incident_id="INC-T-002",
        witness_name="Bob",
        witness_phone="9999999992",
        witness_statement="Minor fender bender",
        category="Minor Crash",
        severity="Low",
        latitude=28.60,
        longitude=77.22,
        landmark="Node B",
        status="Resolved",
        urgency_index=2.5,
        reported_by="citizen_public",
    )
    now = datetime.utcnow()
    disp = Dispatch(
        dispatch_id="DSP-T-001",
        incident_id="INC-T-001",
        vehicle_id=1,
        assigned_by="operator",
        status="On Scene",
        route_time_min=11.0,
        assigned_at=now - timedelta(minutes=6),
        on_scene_at=now,
    )
    admin = User(
        id=1,
        username="admin_test",
        password_hash="hash",
        full_name="Admin User",
        role="SUPER_ADMIN",
    )
    db.add_all([hosp, veh1, veh2, veh3, veh4, inc1, inc2, disp, admin])
    db.commit()
    return admin


class BackendAPILogicTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.SessionLocal = make_test_session()
        self.db = self.SessionLocal()
        self.admin = seed_sample_data(self.db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_analytics_kpis_live_values(self):
        kpis = analytics.get_kpis(db=self.db)
        self.assertEqual(kpis["total_incidents"], 2)
        self.assertEqual(kpis["active_emergencies"], 1)
        self.assertEqual(kpis["critical_incidents"], 1)
        self.assertEqual(kpis["available_vehicles"], 2)
        self.assertEqual(kpis["dispatched_vehicles"], 2)
        self.assertEqual(kpis["available_icu_beds"], 4)
        self.assertEqual(kpis["total_icu_beds"], 10)
        self.assertAlmostEqual(kpis["average_response_time_min"], 6.0, places=1)

    def test_analytics_summary_live_utilization(self):
        summary = analytics.get_analytics_summary(db=self.db)
        # 2 active out of 4 vehicles => 50.0%
        self.assertEqual(summary["vehicle_utilization_pct"], 50.0)
        # 6 occupied out of 10 ICU beds => 60.0%
        self.assertEqual(summary["hospital_icu_occupancy_pct"], 60.0)

    def test_analytics_empty_db_zero_defaults(self):
        empty_engine, EmptySession = make_test_session()
        empty_db = EmptySession()
        try:
            kpis = analytics.get_kpis(db=empty_db)
            summary = analytics.get_analytics_summary(db=empty_db)
            self.assertEqual(kpis["average_response_time_min"], 0.0)
            self.assertEqual(summary["vehicle_utilization_pct"], 0.0)
            self.assertEqual(summary["hospital_icu_occupancy_pct"], 0.0)
        finally:
            empty_db.close()
            empty_engine.dispose()

    def test_export_csv_and_json_filters(self):
        csv_resp = analytics.export_incidents_csv(status="Verified", severity="Critical", db=self.db)
        rows = list(csv.reader(io.StringIO(csv_resp.body.decode("utf-8"))))
        self.assertEqual(len(rows), 2)  # header + 1 matching row
        self.assertEqual(rows[1][0], "INC-T-001")

        json_resp = analytics.export_incidents_json(status="Resolved", severity=None, db=self.db)
        self.assertEqual(json_resp["count"], 1)
        self.assertEqual(json_resp["incidents"][0]["incident_id"], "INC-T-002")

    def test_audit_logs_filter(self):
        self.db.add_all([
            AuditLog(username="admin", role="SUPER_ADMIN", action="LOGIN_SUCCESS", target_entity="AUTH"),
            AuditLog(username="op", role="CONTROL_ROOM_OPERATOR", action="RESERVE_BED", target_entity="RES-1"),
        ])
        self.db.commit()

        result = analytics.list_audit_logs(action="reserve_bed", limit=10, db=self.db, user=self.admin)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["logs"][0]["action"], "RESERVE_BED")

    def test_reservation_id_uniqueness(self):
        ids = {hospitals.generate_reservation_id(self.db) for _ in range(50)}
        self.assertEqual(len(ids), 50)
        for rid in ids:
            self.assertTrue(rid.startswith("RES-"))

    def test_hospital_status_validation(self):
        payload = hospitals.HospitalBedUpdate(status="UnknownState")
        with self.assertRaises(HTTPException) as ctx:
            run_coro(
                hospitals.update_hospital_beds(
                    hospital_id=1, payload=payload, db=self.db, user=self.admin
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_reservation_prevents_double_release_and_invalid_admit(self):
        res = BedReservation(
            reservation_id="RES-T-100",
            hospital_id=1,
            incident_id="INC-T-001",
            patient_identifier="PAT-1",
            bed_type="ICU",
            reserved_by="admin_test",
            patient_handover_status="Pending Arrival",
            status="Pending",
        )
        self.db.add(res)
        self.db.commit()

        with patch.object(hospitals.ws_manager, "broadcast", side_effect=_noop_broadcast):
            run_coro(
                hospitals.handle_reservation_action(
                    reservation_id="RES-T-100",
                    payload=BedReservationAction(action="reject", reason="Full"),
                    db=self.db,
                    user=self.admin,
                )
            )
            hosp = self.db.query(Hospital).filter(Hospital.id == 1).first()
            self.assertEqual(hosp.available_icu_beds, 5)

            # Second reject must fail and must NOT increment beds again
            with self.assertRaises(HTTPException) as ctx:
                run_coro(
                    hospitals.handle_reservation_action(
                        reservation_id="RES-T-100",
                        payload=BedReservationAction(action="reject"),
                        db=self.db,
                        user=self.admin,
                    )
                )
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(hosp.available_icu_beds, 5)

            # Admit after reject must fail
            with self.assertRaises(HTTPException) as admit_ctx:
                run_coro(
                    hospitals.handle_reservation_action(
                        reservation_id="RES-T-100",
                        payload=BedReservationAction(action="admit"),
                        db=self.db,
                        user=self.admin,
                    )
                )
            self.assertEqual(admit_ctx.exception.status_code, 400)

    def test_register_blocks_privilege_escalation_and_short_credentials(self):
        with self.assertRaises(HTTPException) as ctx_role:
            auth.register(
                UserCreate(username="hacker1", password="password123", full_name="Bad Actor", role="SUPER_ADMIN"),
                db=self.db,
            )
        self.assertEqual(ctx_role.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_pw:
            auth.register(
                UserCreate(username="citizen1", password="123", full_name="Short Pass", role="CITIZEN"),
                db=self.db,
            )
        self.assertEqual(ctx_pw.exception.status_code, 400)

        created = auth.register(
            UserCreate(username="citizen_ok", password="password123", full_name="Safe Citizen", role="CITIZEN"),
            db=self.db,
        )
        self.assertEqual(created["user"]["role"], "CITIZEN")
        audit = self.db.query(AuditLog).filter(AuditLog.action == "USER_REGISTERED").first()
        self.assertIsNotNone(audit)

    def test_health_check_reports_live_counts(self):
        with patch.object(backend_main, "SessionLocal", self.SessionLocal):
            data = backend_main.health_check()
        self.assertEqual(data["status"], "healthy")
        self.assertTrue(data["database_connected"])
        self.assertEqual(data["counts"]["incidents_total"], 2)
        self.assertEqual(data["counts"]["incidents_active"], 1)
        self.assertEqual(data["counts"]["vehicles_available"], 2)
        self.assertEqual(data["counts"]["hospitals"], 1)


if __name__ == "__main__":
    unittest.main()
