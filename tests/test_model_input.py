import json
import os
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

import httpx

from packages.ai import llm


REPORT = {
    "day": "2026-12-02",
    "finding": "no_anomaly",
    "summary": "当天对账一致。",
    "report_dau": 60,
    "baseline_dau": 60,
    "drop_percent": 0,
    "evidence": [{"id": "report_window", "rows": [{"day": "2026-12-02", "dau": 60}]}],
}


class ModelInputTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "testing-only", "DEEPSEEK_MODEL": llm.DEFAULT_MODEL,
        }))

    def sent_facts(self, report):
        fact_id = "missing_report" if report["finding"] == "missing_report" else "published_dau"
        content = json.dumps({"fact_ids": [fact_id]})
        response = httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        })
        with patch.object(llm, "_post_report", new_callable=AsyncMock, return_value=(response, 1)) as send:
            llm.explain(report)
        send.assert_awaited_once()
        payload = json.loads(send.await_args.args[0])
        return json.loads(payload["messages"][1]["content"])

    def test_real_date_is_serialized_as_iso_and_zero_is_preserved(self):
        facts = self.sent_facts({**REPORT, "day": date(2026, 12, 2), "report_dau": 0, "drop_percent": 100})
        self.assertEqual(facts["day"], "2026-12-02")
        self.assertEqual(facts["report_dau"], 0)
        self.assertEqual(facts["baseline_dau"], 60)

    def test_missing_report_and_missing_history_are_valid(self):
        for finding, count, rows in (
            ("missing_report", None, []),
            ("insufficient_history", 60, [{"day": "2026-12-02", "dau": 60}]),
        ):
            with self.subTest(finding=finding):
                facts = self.sent_facts({
                    "day": REPORT["day"], "finding": finding, "summary": "部分数据不可用。",
                    "report_dau": count, "evidence": [{"id": "report_window", "rows": rows}],
                })
                self.assertEqual(facts["report_dau"], count)
                self.assertIsNone(facts["baseline_dau"])
                self.assertIsNone(facts["drop_percent"])
                self.assertEqual(facts["evidence"][0]["rows"], rows)

    def test_evidence_contains_only_approved_fields_without_mutating_the_report(self):
        cleaning = {
            "id": "cleaning_user_diff",
            "sql": "SELECT user_id FROM clean_events",
            "parameters": ["test-user"],
            "rows": [{
                "expected_dau": 100, "clean_dau": 60, "missing_users": 40,
                "missing_user_examples": [{"user_id": "test-user"}],
                "missing_by_source": [{"source": "mobile", "missing_users": 40, "user_id": "test-user"}],
            }],
        }
        facts = self.sent_facts({
            **REPORT,
            "evidence": [*REPORT["evidence"], cleaning, {"id": "new_internal_tool", "rows": [{"secret": "unused"}]}],
        })
        self.assertEqual(facts["evidence"][-1], {
            "id": "cleaning_user_diff",
            "rows": [{
                "expected_dau": 100, "clean_dau": 60, "missing_users": 40,
                "missing_by_source": [{"source": "mobile", "missing_users": 40}],
            }],
        })
        self.assertEqual(len(facts["evidence"]), 2)
        self.assertIn("missing_user_examples", cleaning["rows"][0])

    def test_bad_fields_fail_before_any_external_request(self):
        for change, field in (
            ({"day": "2026-02-30"}, "day"),
            ({"report_dau": "60"}, "report_dau"),
            ({"report_dau": -1}, "report_dau"),
            ({"report_dau": None}, "report_dau"),
            ({"drop_percent": float("nan")}, "drop_percent"),
            ({"summary": ""}, "summary"),
            ({"evidence": [{"id": "report_window", "rows": {"dau": 60}}]}, "evidence.0.rows"),
            ({"evidence": [{"id": "report_window", "rows": [{"dau": "60"}]}]}, "evidence.0.rows.0.dau"),
        ):
            with self.subTest(field=field, change=change):
                with patch.object(llm, "_post_report", new_callable=AsyncMock) as send:
                    with self.assertRaises(llm.DeepSeekError) as raised:
                        llm.explain({**REPORT, **change})
                    send.assert_not_called()
                self.assertEqual(raised.exception.code, "invalid_input")
                self.assertEqual(raised.exception.attempts, 0)
                self.assertIn(field, str(raised.exception))

    def test_encoding_failure_also_preserves_the_input_error_type(self):
        with patch.object(llm, "_post_report", new_callable=AsyncMock) as send:
            with self.assertRaises(llm.DeepSeekError) as raised:
                llm.explain({**REPORT, "summary": "错误字符\ud800"})
            send.assert_not_called()
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("invalid_input", 0))
