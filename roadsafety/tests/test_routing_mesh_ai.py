"""
roadsafety/tests/test_routing_mesh_ai.py
========================================
Isolated unit tests for routing, mesh simulator, AI triage, security audit
validation, daily incident trends, and regional hospital capacity summaries.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROADSOS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROADSOS_DIR not in sys.path:
    sys.path.insert(0, ROADSOS_DIR)

from backend.database import Base
from backend.models import AuditLog, Hospital, Incident
from backend.routers import ai, analytics, hospitals, mesh, routing
from backend.schemas import AIAnalyzeRequest, MeshSimulateRequest, RouteRequest
from backend.security import create_access_token, decode_access_token, record_audit


class RoutingMeshAITests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = SessionLocal()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_routing_validation_and_distance(self):
        with self.assertRaises(HTTPException) as ctx:
            routing.compute_route(
                RouteRequest(source_lat=120.0, source_lon=77.2, dest_lat=28.56, dest_lon=77.21)
            )
        self.assertEqual(ctx.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_hosp:
            routing.get_nearest_hospital(latitude=28.6, longitude=-200.0)
        self.assertEqual(ctx_hosp.exception.status_code, 400)

        res = routing.compute_route(
            RouteRequest(source_lat=28.6315, source_lon=77.2167, dest_lat=28.5672, dest_lon=77.2100)
        )
        self.assertTrue(res["route_found"])
        self.assertGreaterEqual(res["total_distance_km"], 0.0)
        self.assertTrue(len(res["path_coords"]) >= 1)

    def test_mesh_validation_and_simulation(self):
        with self.assertRaises(HTTPException) as ctx_hops:
            mesh.simulate_v2x_transmission(
                MeshSimulateRequest(latitude=28.56, longitude=77.21, urgency_index=8.0, hops=25),
                db=self.db,
            )
        self.assertEqual(ctx_hops.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_coords:
            mesh.simulate_v2x_transmission(
                MeshSimulateRequest(latitude=99.0, longitude=77.21, urgency_index=8.0, hops=3),
                db=self.db,
            )
        self.assertEqual(ctx_coords.exception.status_code, 400)

        sim = mesh.simulate_v2x_transmission(
            MeshSimulateRequest(latitude=28.5672, longitude=77.2100, urgency_index=12.0, hops=3),
            db=self.db,
        )
        self.assertEqual(sim["total_hops"], 3)
        logs = mesh.list_relay_logs(limit=10, db=self.db)
        self.assertEqual(len(logs), 1)

    def test_ai_analyze_validation_and_fire_keywords(self):
        with self.assertRaises(HTTPException) as ctx:
            ai.analyze_incident_text(AIAnalyzeRequest(text="   "))
        self.assertEqual(ctx.exception.status_code, 400)

        res = ai.analyze_incident_text(
            AIAnalyzeRequest(text="Vehicle engulfed in flames after blast, 2 injured")
        )
        self.assertTrue(res["fire_mentioned"])
        self.assertTrue(0.0 <= res["confidence_score"] <= 1.0)
        self.assertEqual(res["hazard_level"], "High")

    def test_security_audit_guard_and_utc_jwt(self):
        record_audit(self.db, "", "ADMIN", "TEST", "ENTITY")
        record_audit(self.db, "admin", "ADMIN", "   ", "ENTITY")
        self.assertEqual(self.db.query(AuditLog).count(), 0)

        token = create_access_token({"sub": "tester", "role": "CITIZEN"})
        decoded = decode_access_token(token)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded["sub"], "tester")

    def test_analytics_daily_trends(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.db.add_all([
            Incident(
                incident_id="INC-TR-1",
                witness_name="A",
                witness_phone="111",
                witness_statement="Crash",
                category="Collision",
                severity="Critical",
                latitude=28.56,
                longitude=77.21,
                landmark="N1",
                status="Reported",
                urgency_index=8.0,
                reported_by="citizen_public",
                created_at=now,
            ),
            Incident(
                incident_id="INC-TR-2",
                witness_name="B",
                witness_phone="222",
                witness_statement="Bump",
                category="Minor",
                severity="Low",
                latitude=28.57,
                longitude=77.22,
                landmark="N2",
                status="Resolved",
                urgency_index=2.0,
                reported_by="citizen_public",
                created_at=now - timedelta(days=2),
            ),
        ])
        self.db.commit()

        trends = analytics.get_incident_trends(days=5, db=self.db)
        self.assertEqual(trends["days"], 5)
        self.assertEqual(len(trends["series"]), 5)
        total_sum = sum(day["total"] for day in trends["series"])
        self.assertEqual(total_sum, 2)

    def test_hospitals_regional_summary(self):
        self.db.add_all([
            Hospital(
                id=1,
                name="H1",
                category="L1",
                address="Addr 1",
                latitude=28.56,
                longitude=77.21,
                total_icu_beds=10,
                available_icu_beds=4,
                total_general_beds=20,
                available_general_beds=5,
                emergency_hotline="100",
                status="Operational",
            ),
            Hospital(
                id=2,
                name="H2",
                category="L2",
                address="Addr 2",
                latitude=28.57,
                longitude=77.22,
                total_icu_beds=10,
                available_icu_beds=2,
                total_general_beds=20,
                available_general_beds=15,
                emergency_hotline="101",
                status="Diversion",
            ),
        ])
        self.db.commit()

        summary = hospitals.get_hospitals_summary(db=self.db)
        self.assertEqual(summary["total_hospitals"], 2)
        self.assertEqual(summary["by_status"]["Operational"], 1)
        self.assertEqual(summary["by_status"]["Diversion"], 1)
        self.assertEqual(summary["icu"]["occupied"], 14)
        self.assertEqual(summary["icu"]["occupancy_pct"], 70.0)
        self.assertEqual(summary["general"]["occupancy_pct"], 50.0)


if __name__ == "__main__":
    unittest.main()
