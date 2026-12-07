"""Verify bounded retries and terminal errors for the evidence client."""

import asyncio
import os
import unittest
from datetime import date
from time import perf_counter
from unittest.mock import patch

import httpx

from packages.agent import evidence_client as client
from packages.evidence_service.contracts import DetailsRequest, PrecheckRequest

DAY = date(2026, 12, 2)
VERSION = "0" * 64
VALID_PAYLOAD = {
    "day": DAY.isoformat(), "publish_run_id": None, "version": VERSION,
    "evidence": [{"id": "report_window", "rows": []}],
}


class EvidenceRetryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(client, "RETRY_DELAY_SECONDS", 0))

    def precheck(self, handler):
        with client.EvidenceClient.using(httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://evidence.test",
        )) as evidence:
            return evidence.precheck(PrecheckRequest(day=DAY))

    def test_first_network_error_or_db_unavailability_retries_once(self):
        def unexpected_connection_error(request):
            raise httpx.ConnectError("temporary link failure", request=request)

        for event in (
            unexpected_connection_error,
            lambda _: httpx.Response(503, json={"detail": "evidence_database_unavailable"}),
        ):
            with self.subTest(event=event.__name__):
                calls = []

                def handler(request):
                    calls.append(request)
                    if len(calls) == 1:
                        return event(request)
                    return httpx.Response(200, json=VALID_PAYLOAD)

                result = self.precheck(handler)
                self.assertEqual(result.day, DAY)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0].content, calls[1].content)

    def test_persistent_outage_stops_after_two_attempts(self):
        calls = []

        def unavailable(request):
            calls.append(request)
            return httpx.Response(503, json={"detail": "evidence_database_unavailable"})

        with self.assertRaises(client.EvidenceUnavailable) as raised:
            self.precheck(unavailable)
        error = raised.exception
        self.assertEqual((error.code, error.stage, error.attempts, error.http_status), (
            "evidence_database_unavailable", "precheck", 2, 503,
        ))
        self.assertEqual(len(calls), 2)

    def test_total_budget_interrupts_attempt_even_if_transport_never_returns(self):
        calls = []

        async def never_returns(request):
            calls.append(request)
            await asyncio.sleep(10)

        started = perf_counter()
        with (
            patch.object(client, "ATTEMPT_TIMEOUT_SECONDS", 0.1),
            patch.object(client, "TOTAL_TIMEOUT_SECONDS", 0.16),
            self.assertRaises(client.EvidenceUnavailable) as raised,
        ):
            self.precheck(never_returns)
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("evidence_timeout", 2))
        self.assertEqual(len(calls), 2)
        self.assertLess(perf_counter() - started, 0.8)

    def test_a_read_timeout_then_success_can_be_retried(self):
        calls = []

        async def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ReadTimeout("read timeout", request=request)
            return httpx.Response(200, json=VALID_PAYLOAD)

        self.assertEqual(self.precheck(handler).day, DAY)
        self.assertEqual(len(calls), 2)

    def test_terminal_failures_are_classified_without_retry(self):
        cases = (
            (httpx.Response(401), "evidence_auth_failed"),
            (httpx.Response(403), "evidence_auth_failed"),
            (httpx.Response(503, json={"detail": "evidence_service_unconfigured"}), "evidence_service_unconfigured"),
            (httpx.Response(503, json={"detail": "evidence_database_unconfigured"}), "evidence_service_unconfigured"),
            (httpx.Response(503, json={"detail": "evidence_database_configuration_error"}), "evidence_database_configuration_error"),
            (httpx.Response(200, text="upstream-private-marker"), "evidence_invalid_response"),
            (httpx.Response(200, json={**VALID_PAYLOAD, "evidence": []}), "evidence_invalid_response"),
            (httpx.Response(200, json={**VALID_PAYLOAD, "day": "2026-12-01"}), "evidence_invalid_response"),
        )
        for response, code in cases:
            with self.subTest(code=code, status=response.status_code):
                calls = []

                def handler(request):
                    calls.append(request)
                    return response

                with self.assertRaises(client.EvidenceUnavailable) as raised:
                    self.precheck(handler)
                self.assertEqual((raised.exception.code, raised.exception.attempts), (code, 1))
                self.assertEqual(len(calls), 1)
                self.assertNotIn("upstream-private-marker", str(raised.exception))

    def test_missing_local_settings_fail_before_http(self):
        with (
            patch.dict(os.environ, {"DQ_EVIDENCE_URL": "", "DQ_EVIDENCE_TOKEN": ""}),
            self.assertRaises(client.EvidenceUnavailable) as raised,
        ):
            client.EvidenceClient.connection()
        error = raised.exception
        self.assertEqual((error.code, error.stage, error.attempts), ("evidence_unconfigured", "configuration", 0))

    def test_conflict_hands_control_to_workflow_without_http_retry(self):
        with self.assertRaises(client.EvidenceChanged) as raised:
            self.precheck(lambda _: httpx.Response(409))
        self.assertEqual((raised.exception.code, raised.exception.attempts), ("evidence_changed", 1))

    def test_string_match_result_cannot_confirm_a_replay(self):
        payload = {
            "evidence": [
                {"id": "layer_counts", "rows": [{"raw_all": 100, "raw_at_cutoff": 100, "clean": 60, "report": 60}]},
                {"id": "source_counts", "rows": []},
                {"id": "replay_cleaning_rule", "rows": [{"replay_dau": 60, "matches_clean_users": "false"}]},
            ],
            "replay_status": "completed",
        }
        with (
            client.EvidenceClient.using(httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
                base_url="http://evidence.test",
            )) as evidence,
            self.assertRaises(client.EvidenceUnavailable) as raised,
        ):
            evidence.details(DetailsRequest(day=DAY, publish_run_id=24, version=VERSION))
        self.assertEqual(raised.exception.code, "evidence_invalid_response")

