"""Check both daily alert levels using real demo PostgreSQL evidence."""

from datetime import timedelta
from unittest import TestCase

from packages.agent.workflow import diagnose
from packages.data.fixtures import DAY, SampleDay, populate_days
from packages.data.postgres import connect, create_schema
from packages.evidence_service.service import LocalEvidence


class AlertBandTests(TestCase):
    def test_exact_inclusive_boundaries_and_exclusive_reason(self):
        cases = (
            (83, "no_anomaly", []),
            (82, "raw_activity_drop", ["historical_drop_near_threshold"]),
            (81, "raw_activity_drop", ["historical_drop_near_threshold"]),
            (80, "raw_activity_drop", ["historical_drop"]),
            (79, "raw_activity_drop", ["historical_drop"]),
        )
        history = [SampleDay(DAY + timedelta(days=offset)) for offset in range(-7, 0)]
        for dau, finding, reasons in cases:
            with self.subTest(dau=dau), connect() as db:
                create_schema(db, temporary=True)
                populate_days(db, [*history, SampleDay(DAY, mobile_users=dau - 60)])
                result = diagnose(LocalEvidence(db), DAY.isoformat())
                self.assertEqual(result["drop_percent"], 100 - dau)
                self.assertEqual(result["trigger_reasons"], reasons)
                self.assertEqual(result["finding"], finding)
                evidence = {item["id"]: item["rows"][0] for item in result["evidence"]}
                self.assertEqual(evidence["report_reconciliation"]["trigger_reasons"], reasons)
                if "historical_drop_near_threshold" in reasons:
                    self.assertIn("接近 20% 告警阈值", result["summary"])


    def test_near_threshold_and_reconciliation_coexist(self):
        with connect() as db:
            create_schema(db, temporary=True)
            history = [SampleDay(DAY + timedelta(days=offset)) for offset in range(-7, 0)]
            populate_days(db, [*history, SampleDay(DAY, "report-mismatch", web_users=81, mobile_users=19)])
            result = diagnose(LocalEvidence(db), DAY.isoformat())
            self.assertEqual(result["finding"], "report_mismatch")
            self.assertEqual(result["trigger_reasons"], ["historical_drop_near_threshold", "report_mismatch"])
            self.assertIn("接近 20% 告警阈值", result["summary"])
