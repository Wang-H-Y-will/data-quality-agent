"""PostgreSQL integration checks for the report follow-up queue."""

from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg import sql

from packages.agent.followup.contracts import FollowupResponse
from packages.agent.followup.worker import MAX_ATTEMPTS, process_next_turn
from packages.agent.workflow import diagnose
from packages.api.app import app
from packages.data.diagnosis_runs import complete_run, create_run
from packages.data.fixtures import DAY, seed_database
from packages.data.followup_turns import claim_turn, finish_turn
from packages.data.postgres import connect, create_report_schema
from packages.evidence_service.service import LocalEvidence


class DurableFollowupTest(TestCase):
    @classmethod
    def setUpClass(cls):
        with connect() as db:
            seed_database(db, "filter-loss")
            cls.report = diagnose(LocalEvidence(db), DAY.isoformat())

    def setUp(self):
        self.schema = sql.Identifier("test_followup_" + uuid4().hex)
        with connect() as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(self.schema))
        self.addCleanup(self.drop_schema)
        with self.connect_reports() as db:
            create_report_schema(db)
            self.run_id = create_run(db, DAY)
            complete_run(db, self.run_id, self.report)
            self.running_id = create_run(db, DAY)
        for module in ("packages.api.followup", "packages.agent.followup.worker"):
            db_patch = patch(module + ".connect_reports", self.connect_reports)
            db_patch.start()
            self.addCleanup(db_patch.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.path = f"/diagnoses/{self.run_id}/questions"

    def connect_reports(self):
        db = connect()
        db.execute(sql.SQL("SET search_path TO {}").format(self.schema))
        return db

    def drop_schema(self):
        with connect() as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.schema))

    def submit(self, question, request_id=None):
        response = self.client.post(self.path, json={
            "question": question, "request_id": str(request_id or uuid4()),
        })
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def history(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def claim(self):
        with self.connect_reports() as db:
            return claim_turn(db, lease_seconds=30, max_attempts=MAX_ATTEMPTS)

    def expire_claim(self, turn_id):
        with self.connect_reports() as db:
            db.execute(
                "UPDATE diagnosis_followup_turns SET lease_until = now() - interval '1 second' WHERE id = %s",
                (turn_id,),
            )

    def test_concurrent_duplicates_share_one_turn(self):
        request_id = uuid4()
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.submit("缺失用户来自哪些渠道？", request_id)["id"], range(8)))
        self.assertEqual(set(ids), {self.history()[0]["id"]})
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.history()[0]["status"], "queued")
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(lambda _: process_next_turn(), range(2))), 1)
        self.assertEqual(self.history()[0]["status"], "completed")
        self.assertEqual(self.submit("缺失用户来自哪些渠道？", request_id)["id"], ids[0])
        self.assertNotEqual(self.submit("缺失用户来自哪些渠道？")["id"], ids[0])

    def test_recovery_respects_order_and_keeps_previous_context(self):
        first = self.submit("清洗后少掉的人来自哪里？")
        abandoned = self.claim()
        self.assertEqual(abandoned["id"], first["id"])
        second = self.submit("那手机端呢？")
        self.assertIsNone(self.claim())
        self.expire_claim(first["id"])

        self.assertTrue(process_next_turn())
        self.assertTrue(process_next_turn())
        reopened = TestClient(app)
        self.addCleanup(reopened.close)
        turns = reopened.get(self.path).json()
        self.assertEqual([turn["id"] for turn in turns], [first["id"], second["id"]])
        self.assertEqual([turn["status"] for turn in turns], ["completed", "completed"])
        self.assertIn("40", turns[1]["answer"])
        self.assertTrue(turns[1]["evidence_ids"])
        with self.connect_reports() as db:
            self.assertFalse(finish_turn(db, abandoned, FollowupResponse(
                run_id=self.run_id, status="answered", answer="stale result",
            )))
        self.assertEqual(self.history(), turns)

    def test_exhausted_turn_can_be_retried_without_a_second_row(self):
        turn = self.submit("缺失用户来自哪些渠道？")
        for _ in range(MAX_ATTEMPTS):
            self.assertEqual(self.claim()["id"], turn["id"])
            self.expire_claim(turn["id"])

        self.assertIsNone(self.claim())
        self.assertTrue(self.history()[0]["can_retry"])
        self.assertEqual(self.history()[0]["error_code"], "attempts_exhausted")
        with ThreadPoolExecutor(max_workers=2) as pool:
            path = f"{self.path}/{turn['id']}/retry"
            replies = list(pool.map(lambda _: self.client.post(path), range(2)))
        self.assertTrue(all(reply.status_code == 202 for reply in replies))
        self.assertEqual(len(self.history()), 1)
        self.assertTrue(process_next_turn())
        self.assertEqual(self.history()[0]["status"], "completed")

    def test_scope_and_report_state_are_enforced(self):
        turn = self.submit("给我用户 ID 名单")
        self.assertEqual(turn["result_status"], "out_of_scope")
        self.assertNotIn("ID 名单", self.history()[0]["question"])
        self.assertFalse(process_next_turn())
        for run_id, expected_status in ((self.running_id, 409), (999999, 404)):
            path = f"/diagnoses/{run_id}/questions"
            payload = {"question": "对账差异？", "request_id": str(uuid4())}
            self.assertEqual(self.client.post(path, json=payload).status_code, expected_status)
            self.assertEqual(self.client.get(path).status_code, expected_status)
        self.assertEqual(self.client.post(self.path, json={"question": "对账差异？"}).status_code, 422)
