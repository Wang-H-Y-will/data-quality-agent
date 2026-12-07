import asyncio
import json
import os
import unittest
from functools import partial
from unittest.mock import Mock, patch

import httpx

from packages.ai import llm


REPORT = {
    "day": "2026-12-02",
    "finding": "report_mismatch",
    "summary": "日报汇总差异待核对。",
    "report_dau": 60,
    "evidence": [{"id": "report_window", "rows": [{"dau": 60}]}],
}


def mock_client(handler):
    client_factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    return patch.object(llm.httpx, "AsyncClient", side_effect=client_factory)


def model_response():
    content = json.dumps({"fact_ids": ["published_dau"]})
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]})


class DeepSeekRetryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "testing-only", "DEEPSEEK_MODEL": llm.DEFAULT_MODEL,
        }))
        self.enterContext(patch.object(llm, "RETRY_DELAY_SECONDS", 0))

    def test_transient_connection_failure_is_retried_and_tracked_by_run(self):
        handler = Mock(side_effect=[httpx.ConnectError("connection interrupted"), model_response()])
        with mock_client(handler), self.assertLogs(llm.logger, level="WARNING") as logs:
            result = llm.explain(REPORT, run_id=23)

        self.assertEqual(handler.call_count, 2)
        self.assertEqual(result["attempts"], 2)
        self.assertIn("run_id=23 attempt=1 reason=network_error", logs.output[0])

    def test_persistent_timeout_stops_after_two_attempts(self):
        handler = Mock(side_effect=httpx.ReadTimeout("no response"))
        with mock_client(handler), self.assertLogs(llm.logger, level="WARNING"):
            with self.assertRaises(llm.DeepSeekError) as raised:
                llm.explain(REPORT)

        self.assertEqual(handler.call_count, 2)
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("timeout", 2))

    def test_total_deadline_applies_while_waiting_for_a_response(self):
        requests = []

        async def never_respond(request):
            requests.append(request)
            await asyncio.Event().wait()

        with mock_client(never_respond), patch.object(llm, "TOTAL_TIMEOUT_SECONDS", 0.05):
            with self.assertRaises(llm.DeepSeekError) as raised:
                llm.explain(REPORT)

        self.assertEqual(len(requests), 1)
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("timeout", 1))
        self.assertIn("总等待时间", str(raised.exception))

    def test_invalid_key_and_insufficient_balance_are_not_retried(self):
        for status, code, message in (
            (401, "invalid_api_key", "密钥无效"),
            (402, "insufficient_balance", "余额不足"),
        ):
            with self.subTest(status=status):
                handler = Mock(return_value=httpx.Response(status))
                with mock_client(handler), self.assertRaises(llm.DeepSeekError) as raised:
                    llm.explain(REPORT)
                self.assertEqual(handler.call_count, 1)
                self.assertEqual(raised.exception.details(), {
                    "error": str(raised.exception), "error_code": code, "attempts": 1, "http_status": status,
                })
                self.assertIn(message, str(raised.exception))

    def test_invalid_response_is_not_retried_as_a_network_error(self):
        handler = Mock(return_value=httpx.Response(200, text="invalid JSON"))
        with mock_client(handler), self.assertRaises(llm.DeepSeekError) as raised:
            llm.explain(REPORT)

        self.assertEqual(handler.call_count, 1)
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("invalid_response", 1))
