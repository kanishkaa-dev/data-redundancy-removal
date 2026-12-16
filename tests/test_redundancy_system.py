"""Unit and integration tests for the Data Redundancy Removal System."""

import json
import tempfile
from pathlib import Path
import unittest

from app.classifier import Classification
from app.config import SystemConfig
from app.models import VerifiedRecord
from app.normalizer import normalize_phone, validate_and_normalize
from app.pipeline import RedundancyRemovalPipeline
from app.server import create_app


class RedundancySystemTests(unittest.TestCase):
    """Verify validation, classification, duplicate prevention, and scrubbing."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_cloud.db"
        self.config = SystemConfig(database_url=f"sqlite:///{self.db_path.as_posix()}")
        self.pipeline = RedundancyRemovalPipeline(config=self.config)

    def tearDown(self) -> None:
        self.pipeline.db.engine.dispose()
        self.temp_dir.cleanup()

    def test_normalization_and_validation(self) -> None:
        entry, err = validate_and_normalize(
            {
                "full_name": "  Alice   Johnson ",
                "email": "ALICE.J@Example.COM ",
                "phone": "+1 (555) 234-5678",
                "category": "Customer",
                "payload_text": "Enterprise tier",
            }
        )
        self.assertIsNone(err)
        assert entry is not None
        self.assertEqual(entry.normalized_name, "alice johnson")
        self.assertEqual(entry.normalized_email, "alice.j@example.com")
        self.assertEqual(entry.normalized_phone, "5552345678")
        self.assertEqual(normalize_phone("555-234-5678"), "5552345678")

        bad_entry, bad_err = validate_and_normalize({"email": "not-an-email", "full_name": "Bob"})
        self.assertIsNone(bad_entry)
        self.assertIn("Invalid email", bad_err or "")

    def test_unique_and_exact_redundancy_blocked(self) -> None:
        first = self.pipeline.ingest_one(
            {
                "external_id": "USR-100",
                "full_name": "Alice Johnson",
                "email": "alice@cloudcorp.io",
                "phone": "+1 555-234-5678",
                "category": "customer",
                "payload_text": "Enterprise analytics subscription",
            }
        )
        self.assertTrue(first["accepted"])
        self.assertEqual(first["classification"], Classification.UNIQUE.value)

        # Exact duplicate with whitespace/case variations should normalize to same hash
        dup = self.pipeline.ingest_one(
            {
                "external_id": "usr-100",
                "full_name": "  ALICE  JOHNSON ",
                "email": "ALICE@CLOUDCORP.IO",
                "phone": "555-234-5678",
                "category": "customer",
                "payload_text": "Enterprise analytics subscription!",
            }
        )
        self.assertFalse(dup["accepted"])
        self.assertEqual(dup["classification"], Classification.REDUNDANT_EXACT.value)
        self.assertEqual(self.pipeline.db.get_metrics()["verified_records_count"], 1)

    def test_near_redundancy_blocked(self) -> None:
        self.pipeline.ingest_one(
            {
                "full_name": "Marcus Vance",
                "phone": "555-881-2200",
                "category": "vendor",
                "payload_text": "Cloud storage billing webhook integration",
            }
        )
        near_dup = self.pipeline.ingest_one(
            {
                "full_name": "Marcus  Vance",
                "phone": "(555) 881-2200",
                "category": "vendor",
                "payload_text": "Cloud storage billing webhook integrations",
            }
        )
        self.assertFalse(near_dup["accepted"])
        self.assertEqual(near_dup["classification"], Classification.REDUNDANT_NEAR.value)
        self.assertEqual(self.pipeline.db.get_metrics()["verified_records_count"], 1)

    def test_false_positive_disambiguated_and_appended(self) -> None:
        self.pipeline.ingest_one(
            {
                "external_id": "USR-101",
                "full_name": "Alice Johnson",
                "email": "alice.east@cloudcorp.io",
                "phone": "555-111-2222",
                "category": "customer",
                "payload_text": "Enterprise analytics subscription tier A",
            }
        )
        # Same name & similar payload, but distinct email/external_id/phone => FALSE_POSITIVE
        fp = self.pipeline.ingest_one(
            {
                "external_id": "USR-204",
                "full_name": "Alice Johnson",
                "email": "alice.west@cloudcorp.io",
                "phone": "555-999-8888",
                "category": "customer",
                "payload_text": "Enterprise analytics subscription tier A",
            }
        )
        self.assertTrue(fp["accepted"])
        self.assertEqual(fp["classification"], Classification.FALSE_POSITIVE.value)
        metrics = self.pipeline.db.get_metrics()
        self.assertEqual(metrics["verified_records_count"], 2)
        self.assertEqual(metrics["false_positives_rescued"], 1)

    def test_scrub_removes_preexisting_near_duplicates(self) -> None:
        # Simulate dirty legacy rows already in the cloud table before gate enforcement
        with self.pipeline.db.session_scope() as session:
            session.add(
                VerifiedRecord(
                    external_id=None,
                    full_name="Jordan Lee",
                    email="jordan@example.com",
                    phone="5550001111",
                    category="lead",
                    payload_text="Annual renewal contract",
                    normalized_name="jordan lee",
                    normalized_email="jordan@example.com",
                    normalized_phone="5550001111",
                    content_hash="legacy_hash_1",
                    classification="UNIQUE",
                    verification_status="VERIFIED",
                    source="legacy",
                )
            )
            session.add(
                VerifiedRecord(
                    external_id=None,
                    full_name="Jordan Lee",
                    email="jordan@example.com",
                    phone="5550001111",
                    category="lead",
                    payload_text="Annual renewal contract updated",
                    normalized_name="jordan lee",
                    normalized_email="jordan@example.com",
                    normalized_phone="5550001111",
                    content_hash="legacy_hash_2",
                    classification="UNIQUE",
                    verification_status="VERIFIED",
                    source="legacy",
                )
            )

        report = self.pipeline.run_scrub()
        self.assertEqual(report["scanned_count"], 2)
        self.assertEqual(report["removed_count"], 1)
        self.assertEqual(report["kept_count"], 1)
        self.assertEqual(self.pipeline.db.get_metrics()["verified_records_count"], 1)

    def test_flask_api_endpoints(self) -> None:
        app = create_app(self.config)
        try:
            client = app.test_client()

            health = client.get("/api/health")
            self.assertEqual(health.status_code, 200)

            page = client.get("/")
            self.assertEqual(page.status_code, 200)

            demo_resp = client.post("/api/demo")
            self.assertEqual(demo_resp.status_code, 200)
            demo_data = json.loads(demo_resp.data)
            self.assertEqual(demo_data["summary"]["total"], 5)
            self.assertEqual(demo_data["summary"]["appended"], 3)
            self.assertEqual(demo_data["summary"]["blocked"], 2)

            # Ingest an invalid payload
            bad_resp = client.post("/api/ingest", json={"email": "bad-email", "full_name": "Test"})
            self.assertEqual(bad_resp.status_code, 200)
            bad_data = json.loads(bad_resp.data)
            self.assertFalse(bad_data["accepted"])
            self.assertEqual(bad_data["classification"], Classification.INVALID.value)

            state_resp = client.get("/api/state")
            self.assertEqual(state_resp.status_code, 200)
            state = json.loads(state_resp.data)
            self.assertEqual(state["metrics"]["verified_records_count"], 3)
            self.assertEqual(state["metrics"]["false_positives_rescued"], 1)
            self.assertEqual(state["metrics"]["invalid_rejected"], 1)

            reset_resp = client.post("/api/reset")
            self.assertEqual(reset_resp.status_code, 200)
        finally:
            app.config["PIPELINE"].db.engine.dispose()


if __name__ == "__main__":
    unittest.main()
