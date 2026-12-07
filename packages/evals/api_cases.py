"""Evaluate saved diagnosis results through FastAPI and local PostgreSQL."""

import os
import unittest
from datetime import datetime, time, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from psycopg import sql

from packages.agent.evidence_client import EvidenceClient
from packages.ai.llm import DeepSeekError
from packages.api.app import app
from packages.data.fixtures import DAY, populate_sample
from packages.data.postgres import connect_local, create_schema
from packages.evidence_service.app import app as evidence_app


class CleaningApiCases(unittest.TestCase):
    def _run_case(
        self, case, *, report_dau=60, history_dau=100, expect_lineage=True, prepare=None, model_error=None,
    ):
        database = f"dq_api_eval_{uuid4().hex}"
        identifier = sql.Identifier(database)
        with connect_local("postgres", autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
            try:
                with connect_local(database) as db:
                    create_schema(db)
                    populate_sample(db, case)
                    if prepare is not None:
                        prepare(db)
                    conninfo = db.info.dsn

                with (
                    patch.dict(os.environ, {
                        "DQ_REPORT_DATABASE_URL": conninfo, "DQ_BUSINESS_DATABASE_URL": conninfo,
                        "DQ_EVIDENCE_TOKEN": "integration-test-token", "DQ_DISABLE_LLM": "0",
                    }),
                    patch.object(EvidenceClient, "connection", side_effect=lambda: EvidenceClient.using(
                        httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=evidence_app), base_url="http://evidence.test",
                            headers={"Authorization": "Bearer integration-test-token"},
                        ),
                    )),
                    patch("packages.agent.service.explain", return_value={
                        "provider": "deepseek", "model": "test-model",
                        "summary": "这是基于日报证据生成的测试解释。",
                        "evidence_ids": ["report_window"],
                        "facts": [{
                            "id": "published_dau", "text": "这是基于日报证据生成的测试解释。",
                            "evidence_ids": ["report_window"],
                        }],
                    }, side_effect=model_error) as model,
                    TestClient(app) as client,
                ):
                    response = client.post("/diagnoses", json={"day": DAY.isoformat()})
                    self.assertEqual(response.status_code, 201, response.text)
                    result = response.json()
                    saved = client.get(f"/diagnoses/{result['run_id']}")
                    self.assertEqual(saved.status_code, 200, saved.text)
                    self.assertEqual(saved.json(), result)
                    model.assert_called_once()
                    self.assertEqual(model.call_args.args[0]["finding"], result["finding"])
            finally:
                admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))

        self.assertEqual(result["day"], DAY.isoformat())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["report_dau"], report_dau)
        evidence = {item["id"]: item["rows"] for item in result["evidence"]}
        self.assertEqual([row["dau"] for row in evidence["report_window"]], [history_dau] * 7 + [report_dau])
        if expect_lineage:
            lineage = evidence["report_lineage"][0]
            for field in ("publish_run_id", "clean_run_id", "ingest_run_id"):
                self.assertIsNotNone(lineage[field], msg=field)
        return result, evidence

    def test_dq01_filter_loss(self):
        result, evidence = self._run_case("filter-loss")
        self.assertEqual(result["finding"], "cleaning_rule_misfilter")
        self.assertEqual(result["drop_percent"], 40)
        self.assertEqual(result["llm"]["status"], "completed")
        self.assertEqual(result["llm"]["evidence_ids"], ["report_window"])
        self.assertEqual(result["llm"]["facts"][0]["id"], "published_dau")
        check = evidence["report_reconciliation"][0]
        self.assertEqual(check["status"], "matched")
        self.assertEqual(check["trigger_reasons"], ["historical_drop"])
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual(diff["missing_users"], 40)
        self.assertEqual(diff["missing_sources"], ["mobile"])
        self.assertEqual(diff["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
        self.assertEqual(evidence["report_lineage"][0]["rule_snapshot"]["excluded_sources"], ["mobile"])
        self.assertTrue(evidence["replay_cleaning_rule"][0]["matches_clean_users"])

    def test_dq02_filter_loss_no_rule(self):
        result, evidence = self._run_case("filter-loss-no-rule")
        self.assertEqual(result["finding"], "transform_loss")
        self.assertIn("原因待确认", result["summary"])
        check = evidence["report_reconciliation"][0]
        self.assertEqual(check["status"], "unavailable")
        self.assertEqual(check["trigger_reasons"], ["historical_drop"])
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual(diff["missing_users"], 40)
        self.assertEqual(diff["missing_sources"], ["mobile"])
        self.assertEqual(diff["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
        self.assertIsNone(evidence["report_lineage"][0]["rule_snapshot"])
        self.assertNotIn("replay_cleaning_rule", evidence)

    def test_dq03_web_only(self):
        result, evidence = self._run_case("web-only")
        self.assertEqual(result["finding"], "metric_scope_changed")
        self.assertIsNone(result["baseline_dau"])
        self.assertIsNone(result["drop_percent"])
        self.assertEqual(evidence["report_reconciliation"][0]["trigger_reasons"], ["scope_changed"])
        self.assertEqual(evidence["report_lineage"][0]["metric_scope"]["sources"], ["web"])
        for day in evidence["report_window"][:-1]:
            self.assertEqual(day["metric_scope"]["sources"], ["web", "mobile"])
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual((diff["expected_dau"], diff["clean_dau"], diff["missing_users"]), (60, 60, 0))
        self.assertEqual(diff["missing_by_source"], [])
        self.assertTrue(evidence["replay_cleaning_rule"][0]["matches_clean_users"])

    def test_dq04_late_arrival_across_utc_midnight(self):
        next_day = DAY + timedelta(days=1)
        late_at = datetime.combine(next_day, time(3), timezone.utc)

        def check_ingest_batch(db):
            arrivals = db.execute("""
                SELECT r.day, p.day, r.received_at, COUNT(DISTINCT r.user_id)
                FROM raw_events r JOIN pipeline_runs p ON p.id = r.pipeline_run_id
                WHERE r.day = %s AND r.source = 'mobile' AND r.kind = 'login'
                  AND p.stage = 'ingest' AND p.status = 'succeeded'
                GROUP BY r.day, p.day, r.received_at
            """, (DAY,)).fetchall()
            self.assertEqual(arrivals, [(DAY, next_day, late_at, 40)])

        result, evidence = self._run_case("late-arrival", prepare=check_ingest_batch)
        self.assertEqual(result["finding"], "late_arrival")
        self.assertEqual((result["baseline_dau"], result["drop_percent"]), (100, 40))
        self.assertEqual(evidence["report_lineage"][0]["cutoff"], f"{next_day.isoformat()}T00:00:00Z")
        self.assertEqual(evidence["layer_counts"][0], {
            "raw_all": 100, "raw_at_cutoff": 60, "clean": 60, "report": 60,
        })
        sources = evidence["source_counts"]
        self.assertIn({"source": "mobile", "layer": "raw_all", "dau": 40}, sources)
        self.assertFalse(any(row["source"] == "mobile" and row["layer"] == "raw_at_cutoff" for row in sources))
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual((diff["expected_dau"], diff["clean_dau"]), (60, 60))
        self.assertEqual((diff["missing_users"], diff["extra_users"]), (0, 0))
        self.assertEqual(diff["missing_by_source"], [])
        late = evidence["late_arrival_users"][0]
        self.assertEqual((late["missing_users"], late["unverified_users"]), (40, 0))
        self.assertEqual(late["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
        self.assertNotIn("missing_user_examples", late)
        self.assertNotIn("replay_cleaning_rule", evidence)

    def test_dq05_equal_counts_with_different_users(self):
        def replace_one_user(db):
            updated = db.execute("""
                UPDATE clean_events c SET user_id = 'unexpected-user'
                FROM dau_daily d JOIN pipeline_runs p ON p.id = d.pipeline_run_id
                WHERE d.day = %s AND c.day = d.day AND c.pipeline_run_id = p.upstream_run_id
                  AND c.user_id = '60'
            """, (DAY,))
            self.assertEqual(updated.rowcount, 1)

        result, evidence = self._run_case("activity-drop", prepare=replace_one_user)
        self.assertEqual(result["finding"], "cleaning_membership_mismatch")
        self.assertEqual((result["baseline_dau"], result["drop_percent"]), (100, 40))
        self.assertEqual(evidence["layer_counts"][0], {
            "raw_all": 60, "raw_at_cutoff": 60, "clean": 60, "report": 60,
        })
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual((diff["expected_dau"], diff["clean_dau"]), (60, 60))
        self.assertEqual((diff["missing_users"], diff["extra_users"]), (1, 1))
        self.assertNotIn("missing_user_examples", diff)
        self.assertEqual(diff["missing_by_source"], [{"source": "web", "missing_users": 1}])
        self.assertNotIn("extra_user_examples", diff)
        self.assertEqual(evidence["replay_cleaning_rule"][0], {
            "replay_dau": 60, "matches_clean_users": False,
        })
        self.assertIn("净人数变化为 0", result["summary"])
        self.assertIn("下降在原始层已可见", result["summary"])

    def test_dq06_healthy_report(self):
        result, evidence = self._run_case("healthy", report_dau=100)
        self.assertEqual(result["finding"], "no_anomaly")
        self.assertEqual((result["baseline_dau"], result["drop_percent"]), (100, 0))
        self.assertEqual(set(evidence), {"report_window", "report_lineage", "report_reconciliation"})
        self.assertEqual(evidence["report_reconciliation"][0]["status"], "matched")
        self.assertEqual(evidence["report_reconciliation"][0]["trigger_reasons"], [])

    def test_dq07_report_aggregation_mismatch(self):
        result, evidence = self._run_case("report-mismatch")
        self.assertEqual(result["finding"], "report_mismatch")
        self.assertEqual((result["baseline_dau"], result["drop_percent"]), (100, 40))
        check = evidence["report_reconciliation"][0]
        self.assertEqual(check["trigger_reasons"], ["historical_drop", "report_mismatch"])
        self.assertEqual(check["report_minus_clean"], -40)
        self.assertEqual(evidence["layer_counts"][0], {
            "raw_all": 100, "raw_at_cutoff": 100, "clean": 100, "report": 60,
        })
        self.assertIn({"source": "mobile", "layer": "clean", "dau": 40}, evidence["source_counts"])
        lineage = evidence["report_lineage"][0]
        self.assertEqual(lineage["metric_scope"]["sources"], ["web", "mobile"])
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual((diff["expected_dau"], diff["clean_dau"]), (100, 100))
        self.assertEqual((diff["missing_users"], diff["extra_users"]), (0, 0))
        self.assertEqual(diff["missing_by_source"], [])
        self.assertEqual(evidence["late_arrival_users"][0]["missing_by_source"], [])

    def test_dq08_cleaning_sources_deduplicate_repeated_and_cross_source_events(self):
        def add_duplicate_web_events(db):
            db.execute("""
                INSERT INTO raw_events (day, user_id, source, kind, received_at, pipeline_run_id)
                SELECT day, user_id, 'web', kind, received_at, pipeline_run_id
                FROM raw_events CROSS JOIN generate_series(1, 2)
                WHERE day = %s AND user_id = '61' AND source = 'mobile'
            """, (DAY,))
            db.execute("""
                UPDATE pipeline_runs SET output_rows = output_rows + 2 WHERE day = %s AND stage = 'ingest'
            """, (DAY,))

        _, evidence = self._run_case("filter-loss-no-rule", prepare=add_duplicate_web_events)
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual(diff["missing_users"], 40)
        self.assertEqual(diff["missing_by_source"], [
            {"source": "mobile", "missing_users": 40},
            {"source": "web", "missing_users": 1},
        ])

    def test_dq09_late_and_cleaning_sources_remain_separate_with_multiple_gaps(self):
        def prepare_gaps(db):
            db.execute("""
                INSERT INTO raw_events (day, user_id, source, kind, received_at, pipeline_run_id)
                SELECT day, '1', source, kind, received_at, pipeline_run_id
                FROM raw_events WHERE day = %s AND user_id = '61'
                UNION ALL
                SELECT day, 'unverified', source, kind, received_at, NULL
                FROM raw_events WHERE day = %s AND user_id = '61'
            """, (DAY, DAY))
            db.execute("""
                UPDATE pipeline_runs SET output_rows = output_rows + 1
                WHERE day = %s AND stage = 'ingest'
            """, (DAY + timedelta(days=1),))
            db.execute("""
                DELETE FROM clean_events
                WHERE day = %s AND user_id = ANY(%s::text[])
            """, (DAY, [str(user_id) for user_id in range(51, 61)]))
            db.execute("UPDATE pipeline_runs SET output_rows = 50 WHERE day = %s AND stage = 'clean'", (DAY,))
            db.execute("UPDATE dau_daily SET dau = 40 WHERE day = %s", (DAY,))

        result, evidence = self._run_case("late-arrival", report_dau=40, prepare=prepare_gaps)
        self.assertEqual(result["finding"], "multiple_gaps")
        late = evidence["late_arrival_users"][0]
        self.assertEqual((late["missing_users"], late["unverified_users"]), (40, 1))
        self.assertEqual(late["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
        diff = evidence["cleaning_user_diff"][0]
        self.assertEqual(diff["missing_users"], 10)
        self.assertEqual(diff["missing_by_source"], [{"source": "web", "missing_users": 10}])

    def test_dq10_reconciliation_alone_triggers_diagnosis_with_no_report_drop(self):
        def restore_report_total(db):
            db.execute("UPDATE dau_daily SET dau = 100 WHERE day = %s", (DAY,))

        result, evidence = self._run_case("filter-loss", report_dau=100, prepare=restore_report_total)
        self.assertEqual((result["finding"], result["drop_percent"]), ("multiple_gaps", 0))
        check = evidence["report_reconciliation"][0]
        self.assertEqual(check["trigger_reasons"], ["report_mismatch"])
        self.assertEqual((check["clean_dau"], check["report_dau"], check["report_minus_clean"]), (60, 100, 40))
        self.assertEqual(evidence["layer_counts"][0], {
            "raw_all": 100, "raw_at_cutoff": 100, "clean": 60, "report": 100,
        })

    def test_dq11_reconciliation_uses_approved_sources_in_a_shared_clean_batch(self):
        def publish_web_only(db):
            db.execute("""
                UPDATE dau_daily
                SET dau = 60,
                    metric_scope = jsonb_set(metric_scope, '{sources}', '["web"]'::jsonb)
            """)

        result, evidence = self._run_case("healthy", report_dau=60, history_dau=60, prepare=publish_web_only)
        check = evidence["report_reconciliation"][0]
        self.assertEqual(result["finding"], "no_anomaly")
        self.assertEqual((check["status"], check["clean_dau"], check["report_minus_clean"]), ("matched", 60, 0))
        self.assertEqual(check["clean_batch_rows"], 100)
        self.assertNotIn("layer_counts", evidence)

    def test_dq12_missing_batch_does_not_create_a_false_discrepancy(self):
        def remove_published_batch_link(db):
            db.execute("UPDATE dau_daily SET pipeline_run_id = NULL WHERE day = %s", (DAY,))

        result, evidence = self._run_case(
            "healthy", report_dau=100, expect_lineage=False, prepare=remove_published_batch_link,
        )
        check = evidence["report_reconciliation"][0]
        self.assertEqual(result["finding"], "reconciliation_unavailable")
        self.assertEqual(check["status"], "unavailable")
        self.assertIsNone(check["report_minus_clean"])
        self.assertEqual(check["trigger_reasons"], [])
        self.assertNotIn("layer_counts", evidence)

    def test_model_failure_keeps_the_rule_report_available_in_history(self):
        for code, message, attempts, status in (
            ("fact_validation_failed", "模型解释未通过事实校验。", 1, None),
            ("invalid_input", "模型输入校验失败（report_dau，int_type）。", 0, None),
            ("timeout", "连接 DeepSeek 或读取响应超时。", 2, None),
            ("invalid_api_key", "DeepSeek API 密钥无效，请检查配置。", 1, 401),
            ("insufficient_balance", "DeepSeek API 账户余额不足。", 1, 402),
        ):
            with self.subTest(reason=code):
                failure = DeepSeekError(message, code=code, attempts=attempts, http_status=status)
                result, evidence = self._run_case("filter-loss", model_error=failure)
                self.assertEqual(result["finding"], "cleaning_rule_misfilter")
                self.assertEqual(result["llm"]["status"], "unavailable")
                self.assertEqual(result["llm"]["error_code"], code)
                self.assertEqual(result["llm"]["error"], message)
                self.assertEqual(result["llm"]["http_status"], status)
                self.assertEqual(result["llm"]["attempts"], attempts)
                self.assertEqual(result["llm"]["facts"], [])
                self.assertEqual(evidence["cleaning_user_diff"][0]["missing_users"], 40)


if __name__ == "__main__":
    unittest.main()
