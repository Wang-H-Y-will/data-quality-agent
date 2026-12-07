"""Exercise batch-based inspection deduplication against real PostgreSQL."""

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.types.json import Jsonb

from packages.agent.evidence_client import EvidenceClient, EvidenceUnavailable
from packages.agent.workflow import diagnose
from packages.api.app import app
from packages.data.diagnosis_runs import fail_run
from packages.data.fixtures import DAY, populate_sample
from packages.data.inspections import reserve_inspection
from packages.data.postgres import connect_local, create_schema
from packages.evidence_service.app import app as evidence_app


class InspectionIdempotencyTests(TestCase):
    def setUp(self):
        self.database = "test_inspection_" + uuid4().hex
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        with connect_local("postgres", autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.database)))
        self.addCleanup(self.drop_database)

        with self.connect() as db:
            create_schema(db)
            populate_sample(db, "filter-loss")
            dsn = db.info.dsn
        self.enterContext(patch.dict(os.environ, {
            "DQ_REPORT_DATABASE_URL": dsn, "DQ_BUSINESS_DATABASE_URL": dsn,
            "DQ_EVIDENCE_TOKEN": "inspection-regression-token", "DQ_DISABLE_LLM": "1",
        }))
        self.enterContext(patch.object(EvidenceClient, "connection", side_effect=lambda: EvidenceClient.using(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=evidence_app), base_url="http://evidence.test",
                headers={"Authorization": "Bearer inspection-regression-token"},
            ),
        )))

    def connect(self):
        return connect_local(self.database)

    def drop_database(self):
        with connect_local("postgres", autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(self.database)))

    def target(self):
        response = self.client.get("/internal/inspections/target", params={"day": DAY.isoformat()})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def submit(self, target):
        return self.client.post("/internal/inspections", json=target)

    def rows(self):
        with self.connect() as db:
            return db.execute("""
                SELECT id, inspection_key, status FROM diagnosis_runs WHERE inspection_key IS NOT NULL ORDER BY id
            """).fetchall()

    def replace_publication(self):
        with self.connect() as db:
            return db.execute("""
                WITH publication AS (
                    INSERT INTO pipeline_runs (
                        day, stage, status, started_at, finished_at, upstream_run_id, input_rows, output_rows
                    )
                    SELECT p.day, p.stage, p.status, now(), now(), p.upstream_run_id, p.input_rows, p.output_rows
                    FROM pipeline_runs p JOIN dau_daily d ON d.pipeline_run_id = p.id
                    WHERE d.day = %s
                    RETURNING id
                )
                UPDATE dau_daily SET pipeline_run_id = publication.id
                FROM publication WHERE day = %s RETURNING pipeline_run_id
            """, (DAY, DAY)).fetchone()[0]

    def test_concurrent_submission_creates_one_row_and_one_diagnosis(self):
        target = self.target()
        reservation_gate = Barrier(8)
        entered, resume = Event(), Event()

        def simultaneous_reservation(*args, **kwargs):
            reservation_gate.wait(timeout=8)
            return reserve_inspection(*args, **kwargs)

        def slow_diagnosis(*args, **kwargs):
            entered.set()
            self.assertTrue(resume.wait(12))
            return diagnose(*args, **kwargs)

        with (
            patch("packages.agent.inspection.diagnose", side_effect=slow_diagnosis) as work,
            patch("packages.agent.inspection.reserve_inspection", side_effect=simultaneous_reservation),
            ThreadPoolExecutor(max_workers=8) as pool,
        ):
            submissions = [pool.submit(self.submit, target) for _ in range(8)]
            try:
                self.assertTrue(entered.wait(8))
                early = list(islice(as_completed(submissions, timeout=8), 7))
                others = [future.result() for future in early]
                self.assertTrue(all(response.status_code == 202 for response in others))
                run_id, _, state = self.rows()[0]
                self.assertEqual(len(self.rows()), 1)
                self.assertEqual(state, "running")
                self.assertEqual({response.json()["run_id"] for response in others}, {run_id})
            finally:
                resume.set()
            completed = (set(submissions) - set(early)).pop().result(timeout=8)
            self.assertEqual((completed.status_code, completed.json()["run_id"]), (200, run_id))
            work.assert_called_once()
        self.assertEqual(self.rows()[0][2], "completed")

    def test_completed_report_can_be_replayed_after_response_loss(self):
        target = self.target()
        first = self.submit(target)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["finding"], "cleaning_rule_misfilter")
        with patch.object(EvidenceClient, "connection", side_effect=AssertionError("unnecessary precheck")):
            replay = self.submit(target)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(len(self.rows()), 1)

    def test_new_publication_on_the_same_day_creates_its_own_report(self):
        original = self.target()
        first = self.submit(original)
        new_publication = self.replace_publication()
        target = self.target()
        self.assertEqual(target["publication"], new_publication)
        second = self.submit(target)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(first.json()["run_id"], second.json()["run_id"])
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.submit(original).json(), first.json())
        evidence = {item["id"]: item["rows"] for item in second.json()["evidence"]}
        self.assertEqual(evidence["report_lineage"][0]["publish_run_id"], new_publication)

    def test_stale_unprocessed_target_does_not_diagnose_the_new_publication(self):
        original = self.target()
        self.replace_publication()
        response = self.submit(original)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.rows(), [])

    def test_missing_report_does_not_block_a_later_publication(self):
        with self.connect() as db:
            saved = db.execute("""
                DELETE FROM dau_daily WHERE day = %s RETURNING day, dau, cutoff, pipeline_run_id, metric_scope
            """, (DAY,)).fetchone()
        missing = self.target()
        self.assertEqual(missing["publication"], "missing")
        first = self.submit(missing)
        self.assertEqual(first.json()["finding"], "missing_report")
        self.assertEqual(self.submit(missing).json()["run_id"], first.json()["run_id"])

        with self.connect() as db:
            db.execute("""
                INSERT INTO dau_daily (day, dau, cutoff, pipeline_run_id, metric_scope)
                VALUES (%s, %s, %s, %s, %s)
            """, (*saved[:4], Jsonb(saved[4])))
        second = self.submit(self.target())
        self.assertEqual(second.json()["finding"], "cleaning_rule_misfilter")
        self.assertNotEqual(first.json()["run_id"], second.json()["run_id"])
        self.assertEqual(len(self.rows()), 2)

    def test_failed_or_abandoned_work_reuses_original_report_id(self):
        target = self.target()
        with patch("packages.agent.inspection.diagnose", side_effect=EvidenceUnavailable(
            "evidence_network_error", stage="details",
        )):
            failed = self.submit(target)
        self.assertEqual(failed.status_code, 503, failed.text)
        run_id = failed.json()["detail"]["run_id"]
        self.assertEqual(self.rows()[0][2], "failed")
        with self.connect() as db:
            key = self.rows()[0][1]
            reserved, old_token = reserve_inspection(db, DAY, key, lease_seconds=0)
        self.assertEqual(reserved, run_id)

        recovered = self.submit(target)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["run_id"], run_id)
        self.assertEqual(len(self.rows()), 1)
        with self.connect() as db:
            self.assertFalse(fail_run(db, run_id, "stale", claim_token=old_token))

    def test_manual_calls_keep_creating_separate_reports(self):
        first = self.client.post("/diagnoses", json={"day": DAY.isoformat()})
        second = self.client.post("/diagnoses", json={"day": DAY.isoformat()})
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.json()["run_id"], second.json()["run_id"])
        self.assertEqual(self.rows(), [])
