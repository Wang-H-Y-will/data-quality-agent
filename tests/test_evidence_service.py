"""Cover the internal evidence boundary and safe history projections."""

import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from packages.agent.evidence_client import EvidenceClient
from packages.agent.workflow import diagnose
from packages.data.fixtures import DAY, seed_database
from packages.data.postgres import connect
from packages.evidence_service.app import app


class EvidenceServiceTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"DQ_EVIDENCE_TOKEN": "evidence-test-token"}))
        self.client = self.enterContext(TestClient(app, headers={"Authorization": "Bearer evidence-test-token"}))
        self.payload = {"day": DAY.isoformat()}

    def test_authentication_and_fixed_request_fields(self):
        response = self.client.post("/internal/evidence/precheck", json=self.payload, headers={"Authorization": ""})
        self.assertEqual(response.status_code, 401)
        response = self.client.post("/internal/evidence/precheck", json={**self.payload, "filter": "private-marker"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("private-marker", response.text)

    def test_details_rejects_a_stale_publication(self):
        with connect() as db:
            seed_database(db, "filter-loss")

            @contextmanager
            def transaction():
                yield db

            with patch("packages.evidence_service.app.evidence_transaction", transaction):
                initial = self.client.post("/internal/evidence/precheck", json=self.payload).json()
                request = {**self.payload, "publish_run_id": initial["publish_run_id"], "version": initial["version"]}
                db.execute("""
                    WITH next_publish AS (
                        INSERT INTO pipeline_runs (day, stage, status, started_at, upstream_run_id)
                        SELECT day, stage, status, started_at, upstream_run_id FROM pipeline_runs WHERE id = %s
                        RETURNING id
                    )
                    UPDATE dau_daily SET pipeline_run_id = (SELECT id FROM next_publish) WHERE day = %s
                """, (initial["publish_run_id"], DAY))
                self.assertEqual(self.client.post("/internal/evidence/details", json=request).status_code, 409)
                with EvidenceClient.using(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://evidence.test",
                    headers={"Authorization": "Bearer evidence-test-token"},
                )) as evidence:
                    report = diagnose(evidence, DAY.isoformat())
                batch = next(item["rows"][0] for item in report["evidence"] if item["id"] == "report_lineage")
                self.assertNotEqual(batch["publish_run_id"], initial["publish_run_id"])
                self.assertEqual(report["finding"], "cleaning_rule_misfilter")

    def test_replay_returns_result_without_user_rows(self):
        with connect() as db:
            seed_database(db, "filter-loss")
            db.execute("UPDATE raw_events SET user_id = 'private-marker' WHERE day = %s AND user_id = '61'", (DAY,))

            @contextmanager
            def transaction():
                yield db

            with patch("packages.evidence_service.app.evidence_transaction", transaction):
                initial = self.client.post("/internal/evidence/precheck", json=self.payload).json()
                request = {**self.payload, "publish_run_id": initial["publish_run_id"], "version": initial["version"]}
                response = self.client.post("/internal/evidence/details", json=request)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("private-marker", response.text)
                details = response.json()
                self.assertEqual(details["replay_status"], "completed")
                rows = {item["id"]: item["rows"] for item in details["evidence"]}
                self.assertEqual(rows["replay_cleaning_rule"], [{"replay_dau": 60, "matches_clean_users": True}])
                self.assertEqual(rows["cleaning_user_diff"][0]["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
                self.assertTrue(all(set(item) == {"id", "rows"} for item in details["evidence"]))
                db.execute("UPDATE pipeline_runs SET rule_snapshot = NULL WHERE day=%s AND stage='clean'", (DAY,))
                initial = self.client.post("/internal/evidence/precheck", json=self.payload).json()
                request["version"] = initial["version"]
                unavailable = self.client.post("/internal/evidence/details", json=request).json()
                self.assertEqual(unavailable["replay_status"], "unavailable")
                self.assertEqual(unavailable["replay_reason"], "rule_snapshot_missing")

