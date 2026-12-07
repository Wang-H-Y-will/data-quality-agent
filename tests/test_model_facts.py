import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from packages.ai import llm
from packages.api.schemas import ModelExplanationResponse


REPORT = {
    "day": "2026-12-02", "report_dau": 60, "baseline_dau": 100, "drop_percent": 40,
    "finding": "transform_loss", "summary": "清洗少计 40 人，原因待确认。",
    "evidence": [
        {"id": "report_window", "rows": [{"day": "2026-12-02", "dau": 60}]},
        {"id": "report_lineage", "rows": [{"rule_snapshot": None}]},
        {"id": "cleaning_user_diff", "rows": [{
            "expected_dau": 100, "clean_dau": 60, "missing_users": 40, "extra_users": 0,
            "missing_by_source": [{"source": "mobile", "missing_users": 40}],
        }]},
    ],
}


def provider_reply(answer):
    response = httpx.Response(200, json={
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
    })
    return patch.object(llm, "_post_report", new_callable=AsyncMock, return_value=(response, 1))


class GroundedExplanationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "testing-only", "DEEPSEEK_MODEL": llm.DEFAULT_MODEL,
        }))

    def test_model_orders_facts_and_omitted_uncertainty_is_added(self):
        with provider_reply({"fact_ids": ["historical_change", "published_dau"]}):
            result = llm.explain(REPORT)

        self.assertEqual([item["id"] for item in result["facts"]], [
            "historical_change", "published_dau", "cleaning_difference", "cleaning_cause_pending",
        ])
        self.assertEqual(result["facts"][1]["text"], "当天已发布日报的日活为 60 人。")
        self.assertEqual(result["facts"][2]["evidence_ids"], ["cleaning_user_diff"])
        self.assertIn("缺少当次清洗规则快照", result["summary"])
        self.assertIn("原因待确认", result["summary"])

    def test_valid_json_with_invented_facts_and_citations_is_rejected(self):
        replies = (
            {"fact_ids": ["published_dau"], "summary": "日报有 9999 人。"},
            {"fact_ids": ["published_dau"], "evidence_ids": ["report_lineage"]},
            {"fact_ids": ["cleaning_rule_confirmed"]},
            {"fact_ids": ["published_dau", "published_dau"]},
        )
        for answer in replies:
            with self.subTest(answer=answer), provider_reply(answer) as send:
                with self.assertRaises(llm.DeepSeekError) as raised:
                    llm.explain(REPORT)
                send.assert_awaited_once()
                self.assertEqual(raised.exception.code, "fact_validation_failed")
                self.assertEqual(raised.exception.attempts, 1)
                self.assertNotIn("9999", str(raised.exception))

    def test_verified_rule_cause_links_to_all_supporting_evidence(self):
        confirmed = {
            **REPORT, "finding": "cleaning_rule_misfilter",
            "evidence": [
                REPORT["evidence"][0], REPORT["evidence"][2],
                {"id": "report_lineage", "rows": [{"rule_snapshot": {"version": "source-exclusion-v1"}}]},
                {"id": "replay_cleaning_rule", "rows": [{"replay_dau": 60, "matches_clean_users": True}]},
            ],
        }
        with provider_reply({"fact_ids": ["cleaning_rule_confirmed", "published_dau"]}):
            result = llm.explain(confirmed)

        self.assertIn("确认由该规则造成漏数", result["facts"][0]["text"])
        self.assertEqual(result["facts"][0]["evidence_ids"], [
            "report_lineage", "cleaning_user_diff", "replay_cleaning_rule",
        ])

    def test_multiple_gaps_keep_both_findings_even_when_model_selects_one(self):
        multiple = {
            **REPORT, "finding": "multiple_gaps",
            "evidence": [*REPORT["evidence"], {
                "id": "report_reconciliation",
                "rows": [{"status": "mismatch", "report_minus_clean": -20, "clean_dau": 80, "report_dau": 60}],
            }],
        }
        with provider_reply({"fact_ids": ["cleaning_difference"]}):
            result = llm.explain(multiple)

        self.assertIn("清洗少计 40 人", result["summary"])
        self.assertIn("日报少计 20 人", result["summary"])
        self.assertIn("具体发布原因待确认", result["summary"])

    def test_legacy_model_prose_is_hidden_on_history_retrieval(self):
        explanation = ModelExplanationResponse.model_validate({
            "status": "completed", "provider": "deepseek", "summary": "未核验的旧解释",
            "evidence_ids": ["report_window"],
        })
        self.assertEqual(explanation.status, "unavailable")
        self.assertEqual(explanation.error_code, "legacy_unverified")
        self.assertIsNone(explanation.summary)
