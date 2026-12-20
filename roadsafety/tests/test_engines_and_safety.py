"""
roadsafety/tests/test_engines_and_safety.py
===========================================
Isolated unit tests for vehicle dispatch safety, incident validation/pagination,
evidence filename sanitization, AI triage, routing graph, and V2X BLE mesh CRC-32.
"""

import os
import sys
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROADSOS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROADSOS_DIR not in sys.path:
    sys.path.insert(0, ROADSOS_DIR)

from backend.database import Base
from backend.models import Dispatch, Incident, User, Vehicle
from backend.routers import incidents, vehicles
from backend.schemas import IncidentPublicCreate, IncidentVerifyRequest
from modules.mesh_simulator import MeshPacket, _decode_and_verify, _encode_packet
from modules.routing_engine import GraphRoutingEngine
from modules.triage_engine import IntelligentTriageEngine


def run_coro(coro):
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


async def _noop_broadcast(*args, **kwargs):
    return None


class EngineAndSafetyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = SessionLocal()

        self.admin = User(
            id=1,
            username="op_test",
            password_hash="hash",
            full_name="Operator",
            role="SUPER_ADMIN",
        )
        self.veh = Vehicle(
            id=1,
            callsign="AMB-99",
            vehicle_type="ambulance",
            label="Amb 99",
            station_base="CP",
            current_lat=28.6315,
            current_lon=77.2167,
            crew_lead="Lead 99",
            status="Available",
        )
        self.inc1 = Incident(
            incident_id="INC-S-001",
            witness_name="W1",
            witness_phone="9999990001",
            witness_statement="Fire near flyover",
            category="Fire/Explosion",
            severity="Critical",
            latitude=28.5672,
            longitude=77.2100,
            landmark="AIIMS Flyover",
            status="Reported",
            urgency_index=9.0,
            reported_by="citizen_public",
        )
        self.inc2 = Incident(
            incident_id="INC-S-002",
            witness_name="W2",
            witness_phone="9999990002",
            witness_statement="Minor bumper scratch",
            category="Minor Crash",
            severity="Low",
            latitude=28.6100,
            longitude=77.2200,
            landmark="India Gate",
            status="Verified",
            urgency_index=3.0,
            reported_by="citizen_public",
        )
        self.db.add_all([self.admin, self.veh, self.inc1, self.inc2])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_dispatch_id_uniqueness_and_eta_estimate(self):
        ids = {vehicles.generate_dispatch_id(self.db) for _ in range(50)}
        self.assertEqual(len(ids), 50)
        self.assertTrue(all(d.startswith("DSP-") for d in ids))

        dist_km, eta_min = vehicles._estimate_distance_and_eta(28.6315, 77.2167, 28.5672, 77.2100)
        self.assertGreater(dist_km, 5.0)
        self.assertGreater(eta_min, 5.0)

    def test_cancel_dispatch_blocks_finalized_state(self):
        dsp = Dispatch(
            dispatch_id="DSP-S-100",
            incident_id="INC-S-001",
            vehicle_id=1,
            assigned_by="op_test",
            status="Completed",
        )
        self.db.add(dsp)
        self.db.commit()

        with self.assertRaises(HTTPException) as ctx:
            run_coro(vehicles.cancel_dispatch(dispatch_id="DSP-S-100", db=self.db, user=self.admin))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_validate_coordinates_bounds(self):
        with self.assertRaises(HTTPException) as ctx_lat:
            vehicles._validate_coordinates(95.0, 77.2)
        self.assertEqual(ctx_lat.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_lon:
            vehicles._validate_coordinates(28.6, 181.0)
        self.assertEqual(ctx_lon.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_inc:
            run_coro(
                incidents.report_incident(
                    IncidentPublicCreate(
                        witness_statement="Crash on road",
                        latitude=-95.0,
                        longitude=77.2,
                    ),
                    db=self.db,
                    user=None,
                )
            )
        self.assertEqual(ctx_inc.exception.status_code, 400)

    def test_incident_pagination_and_verify_validation(self):
        page = incidents.get_incidents(
            status_filter=None, category_filter=None, search=None, limit=1, offset=1, db=self.db
        )
        self.assertEqual(len(page), 1)

        with self.assertRaises(HTTPException) as ctx:
            run_coro(
                incidents.verify_incident(
                    incident_id="INC-S-001",
                    payload=IncidentVerifyRequest(status="BogusStatus", verification_reason="bad"),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)

        with patch.object(incidents.ws_manager, "broadcast", side_effect=_noop_broadcast):
            ok = run_coro(
                incidents.verify_incident(
                    incident_id="INC-S-001",
                    payload=IncidentVerifyRequest(status="Verified", verification_reason="CCTV confirmed"),
                    db=self.db,
                    user=self.admin,
                )
            )
        self.assertTrue(ok["success"])
        self.assertEqual(ok["status"], "Verified")

    def test_evidence_filename_sanitization(self):
        sanitized = incidents.sanitize_evidence_filename("../../evil/crash photo!!.JPG")
        self.assertNotIn("..", sanitized)
        self.assertNotIn("/", sanitized)
        self.assertTrue(sanitized.endswith(".jpg"))

        with self.assertRaises(HTTPException) as ctx_ext:
            incidents.sanitize_evidence_filename("payload.exe")
        self.assertEqual(ctx_ext.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_empty:
            incidents.sanitize_evidence_filename("")
        self.assertEqual(ctx_empty.exception.status_code, 400)

    def test_triage_engine_critical_fire_detection(self):
        engine = IntelligentTriageEngine()
        res = engine.analyze("Fuel tanker explosion with thick smoke and 3 casualties trapped")
        self.assertGreaterEqual(res.urgency_index, 7.0)
        self.assertTrue(len(res.recommended_units) > 0)

    def test_routing_engine_nearest_node_and_mesh_crc(self):
        router = GraphRoutingEngine(seed=42)
        node = router.find_nearest_node(28.5672, 77.2100)
        self.assertIsInstance(router.get_node_label(node), str)

        pkt = MeshPacket(
            latitude=28.5672, longitude=77.2100, urgency=9.5, timestamp=int(time.time()), sequence=1
        )
        raw = _encode_packet(pkt)
        self.assertEqual(len(raw), 24)
        valid, _, _ = _decode_and_verify(raw)
        self.assertTrue(valid)

        # Flipping one byte must break CRC-32 validation
        corrupted = bytearray(raw)
        corrupted[5] ^= 0xFF
        valid_corrupted, _, _ = _decode_and_verify(bytes(corrupted))
        self.assertFalse(valid_corrupted)


if __name__ == "__main__":
    unittest.main()
