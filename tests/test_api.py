import unittest
from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg import OperationalError

from packages.agent.evidence_client import EvidenceUnavailable
from packages.agent.service import DiagnosisFailed
from packages.api.app import app


class DiagnosisApiTest(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))

    def test_invalid_date_does_not_start_a_diagnosis(self):
        with patch("packages.api.app.run_diagnosis") as run:
            response = self.client.post("/diagnoses", json={"day": "2026-02-30"})
        self.assertEqual(response.status_code, 422)
        run.assert_not_called()

    def test_missing_run_returns_not_found(self):
        with patch("packages.api.app.get_diagnosis", return_value=None):
            response = self.client.get("/diagnoses/123")
        self.assertEqual(response.status_code, 404)

    def test_failed_request_returns_the_run_identifier(self):
        with patch("packages.api.app.run_diagnosis", side_effect=DiagnosisFailed(17)):
            response = self.client.post("/diagnoses", json={"day": "2026-12-02"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"]["run_id"], 17)

    def test_evidence_failure_shows_safe_reason_and_run_id(self):
        cases = (
            ("evidence_auth_failed", 401, 503, 1),
            ("evidence_invalid_response", 200, 502, 1),
            ("evidence_timeout", None, 504, 2),
        )
        for code, upstream_status, expected_status, attempts in cases:
            with self.subTest(code=code):
                failure = EvidenceUnavailable(code, stage="details", attempts=attempts, http_status=upstream_status)
                with patch("packages.api.app.run_diagnosis", side_effect=DiagnosisFailed(23, failure)):
                    response = self.client.post("/diagnoses", json={"day": "2026-12-02"})
                self.assertEqual(response.status_code, expected_status)
                self.assertEqual(response.json()["detail"], {
                    "code": code, "run_id": 23, "stage": "details", "message": str(failure),
                    "attempts": attempts, "upstream_status": upstream_status,
                })

    def test_database_connection_failure_returns_service_unavailable(self):
        with patch("packages.api.app.run_diagnosis", side_effect=OperationalError()):
            response = self.client.post("/diagnoses", json={"day": "2026-12-02"})
        self.assertEqual(response.status_code, 503)

    def test_landing_workspace_and_javascript_are_served_from_the_application(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page.headers["content-type"])
        self.assertIn("/frontend/styles/landing.css", page.text)
        self.assertIn('href="/workspace"', page.text)
        self.assertIn("data-showcase", page.text)
        landing_script = self.client.get("/frontend/landing.js")
        self.assertEqual(landing_script.status_code, 200)
        font = self.client.get("/frontend/fonts/instrument-sans-variable.ttf")
        self.assertEqual(font.status_code, 200)
        workspace = self.client.get("/workspace")
        self.assertEqual(workspace.status_code, 200)
        self.assertIn("/frontend/main.js", workspace.text)
        script = self.client.get("/frontend/main.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("javascript", script.headers["content-type"])

    def test_legacy_diagnosis_link_redirects_to_workspace(self):
        response = self.client.get("/?run_id=21", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/workspace?run_id=21")

    def test_history_filters_by_statistic_day_and_validates_limit(self):
        row = {
            "run_id": 21, "day": "2026-12-02", "status": "completed",
            "started_at": "2026-12-05T10:00:00Z", "finding": "cleaning_rule_misfilter", "report_dau": 60,
        }
        with patch("packages.api.app.list_diagnoses", return_value=[row]) as list_diagnoses:
            response = self.client.get("/diagnoses", params={"day": "2026-12-02", "limit": 10})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), [row])
            list_diagnoses.assert_called_once_with(date(2026, 12, 2), 10)
            self.assertEqual(self.client.get("/diagnoses", params={"limit": 101}).status_code, 422)
            self.assertEqual(list_diagnoses.call_count, 1)
