import unittest
from datetime import datetime, time, timedelta, timezone

from packages.agent.workflow import diagnose
from packages.evidence_service.service import LocalEvidence
from packages.data.fixtures import DAY, seed_database
from packages.data.postgres import connect


class DiagnosisTest(unittest.TestCase):
    def test_known_scenarios(self):
        expected = {
            "late-arrival": ("late_arrival", (100, 60, 60, 60)),
            "report-mismatch": ("report_mismatch", (100, 100, 100, 60)),
            "activity-drop": ("raw_activity_drop", (60, 60, 60, 60)),
            "healthy": ("no_anomaly", None),
        }
        for case, (finding, layer_counts) in expected.items():
            with self.subTest(case=case), connect() as db:
                seed_database(db, case)
                result = diagnose(LocalEvidence(db), DAY.isoformat())
                self.assertEqual(result["finding"], finding)
                self.assertEqual(result["baseline_dau"], 100)
                by_id = {item["id"]: item["rows"][0] for item in result["evidence"]}
                if layer_counts is not None:
                    self.assertEqual(tuple(by_id["layer_counts"].values()), layer_counts)
                    self.assertEqual(result["drop_percent"], 40)
                    diff = by_id["cleaning_user_diff"]
                    self.assertEqual((diff["missing_users"], diff["extra_users"]), (0, 0))
                    self.assertNotIn("replay_cleaning_rule", by_id)
                else:
                    self.assertEqual(by_id["report_reconciliation"]["status"], "matched")
                    self.assertNotIn("layer_counts", by_id)
                    self.assertEqual(result["report_dau"], 100)

    def test_missing_report_and_history_are_distinct(self):
        for delete_sql, expected, evidence_count in [
            ("DELETE FROM dau_daily WHERE day = '2026-12-02'", "missing_report", 1),
            ("DELETE FROM dau_daily WHERE day = '2026-12-01'", "insufficient_history", 3),
        ]:
            with self.subTest(expected=expected), connect() as db:
                seed_database(db, "healthy")
                db.execute(delete_sql)
                result = diagnose(LocalEvidence(db), DAY.isoformat())
                self.assertEqual(result["finding"], expected)
                self.assertEqual(len(result["evidence"]), evidence_count)

    def test_confirmed_report_mismatch_triggers_even_when_history_is_incomplete(self):
        with connect() as db:
            seed_database(db, "report-mismatch")
            db.execute("DELETE FROM dau_daily WHERE day = %s", (DAY - timedelta(days=1),))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            self.assertEqual(result["finding"], "report_mismatch")
            self.assertEqual(result["trigger_reasons"], ["report_mismatch"])
            self.assertIsNone(result["baseline_dau"])
            self.assertIsNone(result["drop_percent"])
            self.assertIn("无法计算可比降幅", result["summary"])

    def test_cleaning_acceptance_cases(self):
        cases = (
            ("filter-loss", "cleaning_rule_misfilter", 100, 40),
            ("filter-loss-no-rule", "transform_loss", 100, 40),
            ("web-only", "metric_scope_changed", 60, 0),
        )
        for case, finding, expected_dau, missing in cases:
            with self.subTest(case=case), connect() as db:
                seed_database(db, case)
                result = diagnose(LocalEvidence(db), DAY.isoformat())
                evidence = {item["id"]: item["rows"] for item in result["evidence"]}
                lineage = evidence["report_lineage"][0]
                diff = evidence["cleaning_user_diff"][0]
                self.assertEqual(result["finding"], finding)
                self.assertEqual(result["report_dau"], 60)
                self.assertIsNotNone(lineage["publish_run_id"])
                self.assertIsNotNone(lineage["clean_run_id"])
                self.assertIsNotNone(lineage["ingest_run_id"])
                self.assertEqual((diff["expected_dau"], diff["clean_dau"], diff["missing_users"]),
                                 (expected_dau, 60, missing))
                self.assertEqual(diff["missing_sources"], ["mobile"] if missing else [])
                if case == "filter-loss-no-rule":
                    self.assertIsNone(lineage["rule_snapshot"])
                    self.assertNotIn("replay_cleaning_rule", evidence)
                    self.assertIn("原因待确认", result["summary"])
                else:
                    self.assertTrue(evidence["replay_cleaning_rule"][0]["matches_clean_users"])
                    self.assertEqual(lineage["rule_snapshot"]["excluded_sources"], ["mobile"])
                if case == "web-only":
                    self.assertIsNone(result["drop_percent"])
                    self.assertEqual(lineage["metric_scope"]["sources"], ["web"])
                    self.assertIn("历史日报统计口径不同", result["summary"])

    def test_equal_replay_count_with_different_users_stays_unconfirmed(self):
        with connect() as db:
            seed_database(db, "filter-loss")
            db.execute("""
                UPDATE clean_events SET user_id = '61', source = 'mobile'
                WHERE day = %s AND user_id = '60'
            """, (DAY,))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            replay = result["evidence"][-1]["rows"][0]
            self.assertEqual(replay, {"replay_dau": 60, "matches_clean_users": False})
            self.assertEqual(result["finding"], "transform_loss")

    def test_equal_headcounts_still_reveal_wrong_users(self):
        cases = (
            ("activity-drop", "cleaning_membership_mismatch", "下降在原始层已可见"),
            ("late-arrival", "multiple_gaps", "截止后收到的事件"),
            ("report-mismatch", "multiple_gaps", "日报人数与清洗层重算人数不一致"),
        )
        for case, finding, layer_summary in cases:
            with self.subTest(case=case), connect() as db:
                seed_database(db, case)
                db.execute("""
                    UPDATE clean_events SET user_id = 'unexpected-user'
                    WHERE day = %s AND user_id = '60'
                """, (DAY,))
                result = diagnose(LocalEvidence(db), DAY.isoformat())
                evidence = {item["id"]: item["rows"][0] for item in result["evidence"]}
                layers = evidence["layer_counts"]
                diff = evidence["cleaning_user_diff"]
                self.assertEqual(result["finding"], finding)
                self.assertEqual((layers["raw_at_cutoff"], layers["clean"]), (diff["expected_dau"], diff["clean_dau"]))
                self.assertEqual(layers["raw_at_cutoff"], layers["clean"])
                self.assertEqual(result["report_dau"], 60)
                self.assertEqual((diff["missing_users"], diff["extra_users"]), (1, 1))
                self.assertEqual(diff["missing_by_source"], [{"source": "web", "missing_users": 1}])
                self.assertNotIn("missing_user_examples", diff)
                self.assertNotIn("extra_user_examples", diff)
                self.assertFalse(evidence["replay_cleaning_rule"]["matches_clean_users"])
                self.assertIn("净人数变化为 0", result["summary"])
                self.assertIn(layer_summary, result["summary"])

    def test_same_count_membership_mismatch_without_rule_retains_evidence(self):
        with connect() as db:
            seed_database(db, "activity-drop")
            db.execute("UPDATE pipeline_runs SET rule_snapshot = NULL WHERE day = %s AND stage = 'clean'", (DAY,))
            db.execute("UPDATE clean_events SET user_id = 'unexpected-user' WHERE day = %s AND user_id = '60'", (DAY,))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            self.assertEqual(result["finding"], "cleaning_membership_mismatch")
            self.assertEqual(result["evidence"][-1]["id"], "cleaning_user_diff")
            self.assertIn("缺少该清洗批次的实际规则快照，原因待确认", result["summary"])

    def test_diagnosis_follows_published_batch_after_same_day_rerun(self):
        with connect() as db:
            seed_database(db, "filter-loss")
            rerun_id = db.execute("""
                INSERT INTO pipeline_runs (day, stage, status, started_at, finished_at, upstream_run_id)
                SELECT day, stage, status, finished_at + interval '2 hours', finished_at + interval '2 hours',
                       upstream_run_id
                FROM pipeline_runs WHERE day = %s AND stage = 'clean'
                RETURNING id
            """, (DAY,)).fetchone()[0]
            db.execute("""
                INSERT INTO clean_events (day, user_id, source, pipeline_run_id)
                SELECT DISTINCT day, user_id, source, %s FROM active_events WHERE day = %s
            """, (rerun_id, DAY))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            evidence = {item["id"]: item["rows"][0] for item in result["evidence"]}
            self.assertNotEqual(evidence["report_lineage"]["clean_run_id"], rerun_id)
            self.assertEqual(evidence["layer_counts"]["clean"], 60)
            self.assertEqual(result["finding"], "cleaning_rule_misfilter")

    def test_excluded_source_does_not_drop_users_still_active_on_web(self):
        with connect() as db:
            seed_database(db, "filter-loss")
            db.execute("""
                INSERT INTO raw_events (day, user_id, source, kind, received_at, pipeline_run_id)
                SELECT day, user_id, 'mobile', kind, received_at, pipeline_run_id
                FROM raw_events WHERE day = %s AND user_id = '1' AND kind = 'login'
            """, (DAY,))
            db.execute("""
                UPDATE pipeline_runs SET output_rows = output_rows + 1 WHERE day = %s AND stage = 'ingest'
            """, (DAY,))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            evidence = {item["id"]: item["rows"] for item in result["evidence"]}
            sources = evidence["source_counts"]
            self.assertIn({"source": "mobile", "layer": "raw_at_cutoff", "dau": 41}, sources)
            self.assertEqual(evidence["cleaning_user_diff"][0]["missing_users"], 40)
            self.assertEqual(
                evidence["cleaning_user_diff"][0]["missing_by_source"], [{"source": "mobile", "missing_users": 40}],
            )
            self.assertEqual(result["finding"], "cleaning_rule_misfilter")

    def test_after_midnight_receipts_use_next_batch_and_keep_event_day(self):
        next_day = DAY + timedelta(days=1)
        cutoff = datetime.combine(next_day, time.min, timezone.utc)
        with connect() as db:
            seed_database(db, "late-arrival")
            report_cutoff = db.execute("SELECT cutoff FROM dau_daily WHERE day = %s", (DAY,)).fetchone()[0]
            self.assertEqual(report_cutoff, cutoff)
            arrivals = db.execute("""
                SELECT r.day, p.day, r.received_at, p.started_at, p.finished_at, COUNT(*)
                FROM raw_events r JOIN pipeline_runs p ON p.id = r.pipeline_run_id
                WHERE r.day = %s AND r.source = 'mobile'
                GROUP BY r.day, p.day, r.received_at, p.started_at, p.finished_at
            """, (DAY,)).fetchall()
            self.assertEqual(arrivals, [
                (DAY, next_day, cutoff + timedelta(hours=3), cutoff, cutoff + timedelta(days=1), 40),
            ])
            db.execute("""
                UPDATE raw_events SET received_at = %s WHERE day = %s AND user_id = '61'
            """, (cutoff, DAY))
            db.execute("""
                INSERT INTO raw_events (day, user_id, source, kind, received_at, pipeline_run_id)
                SELECT day, 'next-day-user', 'mobile', 'login', %s, id
                FROM pipeline_runs WHERE day = %s AND stage = 'ingest'
            """, (cutoff + timedelta(hours=3), next_day))

            result = diagnose(LocalEvidence(db), DAY.isoformat())
            self.assertEqual(result["finding"], "late_arrival")
            counts = next(item["rows"][0] for item in result["evidence"] if item["id"] == "layer_counts")
            self.assertEqual([counts[name] for name in ("raw_all", "raw_at_cutoff", "clean", "report")], [100, 60, 60, 60])
            late = next(item["rows"][0] for item in result["evidence"] if item["id"] == "late_arrival_users")
            self.assertEqual(late["missing_users"], 40)
            self.assertEqual(late["missing_by_source"], [{"source": "mobile", "missing_users": 40}])
            self.assertNotIn("missing_user_examples", late)

    def test_late_arrivals_outside_the_approved_sources_do_not_count_as_dau_loss(self):
        next_day = DAY + timedelta(days=1)
        cutoff = datetime.combine(next_day, time.min, timezone.utc)
        with connect() as db:
            seed_database(db, "web-only")
            late_batch = db.execute("""
                INSERT INTO pipeline_runs (day, stage, status, started_at, finished_at, output_rows)
                VALUES (%s, 'ingest', 'succeeded', %s, %s, 40)
                RETURNING id
            """, (next_day, cutoff, cutoff + timedelta(days=1))).fetchone()[0]
            db.execute("""
                UPDATE raw_events SET received_at = %s, pipeline_run_id = %s
                WHERE day = %s AND source = 'mobile'
            """, (cutoff + timedelta(hours=2), late_batch, DAY))
            db.execute("""
                UPDATE pipeline_runs SET output_rows = output_rows - 40 WHERE day = %s AND stage = 'ingest'
            """, (DAY,))
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            evidence = {item["id"]: item["rows"][0] for item in result["evidence"]}
            self.assertEqual(result["finding"], "metric_scope_changed")
            self.assertGreater(evidence["layer_counts"]["raw_all"], evidence["layer_counts"]["raw_at_cutoff"])
            self.assertEqual(evidence["late_arrival_users"]["missing_users"], 0)

    def test_cutoff_inclusion_preserves_legacy_reports_with_inclusive_rule(self):
        with connect() as db:
            seed_database(db, "filter-loss")
            db.execute("""
                UPDATE raw_events r SET received_at = d.cutoff
                FROM dau_daily d WHERE r.day = d.day AND r.day = %s AND r.user_id = '61'
            """, (DAY,))
            current = diagnose(LocalEvidence(db), DAY.isoformat())
            current_counts = next(item["rows"][0] for item in current["evidence"] if item["id"] == "layer_counts")
            self.assertEqual(current_counts["raw_at_cutoff"], 99)
            current_late = next(item["rows"][0] for item in current["evidence"] if item["id"] == "late_arrival_users")
            self.assertEqual(current_late["missing_users"], 1)

            db.execute("UPDATE dau_daily SET metric_scope = metric_scope - 'cutoff_inclusive'")
            db.execute("""
                UPDATE pipeline_runs SET rule_snapshot = rule_snapshot - 'cutoff_inclusive'
                WHERE stage = 'clean'
            """)
            legacy = diagnose(LocalEvidence(db), DAY.isoformat())
            legacy_counts = next(item["rows"][0] for item in legacy["evidence"] if item["id"] == "layer_counts")
            self.assertEqual(legacy_counts["raw_at_cutoff"], 100)
            self.assertEqual(legacy["finding"], "cleaning_rule_misfilter")
            legacy_late = next(item["rows"][0] for item in legacy["evidence"] if item["id"] == "late_arrival_users")
            self.assertEqual(legacy_late["missing_users"], 0)
