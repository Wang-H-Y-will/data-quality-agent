"""Run a diagnosis from one consistent snapshot and persist its outcome."""

import logging
import os
from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

import psycopg

from packages.agent.evidence_client import EvidenceClient, EvidenceUnavailable
from packages.agent.workflow import diagnose
from packages.ai.llm import DeepSeekError, explain
from packages.data.diagnosis_runs import (
    InspectionClaimLost, complete_run, create_run, fail_run, list_runs, read_run, save_explanation,
)
from packages.data.postgres import connect_reports

logger = logging.getLogger(__name__)
FAILURE_MESSAGE = "诊断执行失败，请按诊断编号查看服务日志。"


class DiagnosisFailed(RuntimeError):
    def __init__(self, run_id: int, evidence_error: EvidenceUnavailable | None = None):
        super().__init__(str(evidence_error) if evidence_error else FAILURE_MESSAGE)
        self.run_id = run_id
        self.evidence_error = evidence_error


def run_diagnosis(day: date) -> dict[str, Any]:
    def collect() -> dict[str, Any]:
        with EvidenceClient.connection() as evidence:
            return diagnose(evidence, day.isoformat())

    with connect_reports() as db:
        run_id = create_run(db, day)
    return run_saved_diagnosis(run_id, collect)


def run_saved_diagnosis(
    run_id: int, collect: Callable[[], dict[str, Any]], *, claim_token: UUID | None = None,
) -> dict[str, Any]:
    try:
        report = collect()
        with connect_reports() as db:
            complete_run(db, run_id, report, claim_token=claim_token)
            saved = read_run(db, run_id)
            if saved is None:
                raise RuntimeError("Could not retrieve the completed diagnosis.")
    except InspectionClaimLost:
        return read_saved_diagnosis(run_id)
    except Exception as exc:
        evidence_error = exc if isinstance(exc, EvidenceUnavailable) else None
        failure = DiagnosisFailed(run_id, evidence_error)
        if evidence_error:
            logger.warning(
                "Evidence failed run_id=%s stage=%s code=%s attempts=%s upstream_status=%s",
                run_id, evidence_error.stage, evidence_error.code, evidence_error.attempts, evidence_error.http_status,
            )
        else:
            logger.warning("Diagnosis failed run_id=%s error=%s", run_id, type(exc).__name__)
        try:
            with connect_reports() as recovery:
                updated = fail_run(recovery, run_id, str(failure), claim_token=claim_token)
            if claim_token is not None and not updated:
                return read_saved_diagnosis(run_id)
        except psycopg.Error:
            logger.exception("Could not persist failure status for diagnosis %s", run_id)
        raise failure from exc

    if os.getenv("DQ_DISABLE_LLM", "1") == "1":
        return saved
    try:
        explanation = {"status": "completed", **explain(report, run_id=run_id)}
    except DeepSeekError as exc:
        logger.warning(
            "Model explanation unavailable run_id=%s reason=%s http_status=%s attempts=%s message=%s",
            run_id, exc.code, exc.http_status, exc.attempts, exc,
        )
        explanation = {"status": "unavailable", "provider": "deepseek", **exc.details()}

    try:
        with connect_reports() as db:
            save_explanation(db, run_id, explanation)
    except psycopg.Error:
        logger.exception("Could not persist the model explanation for diagnosis %s", run_id)
        return saved
    return {**saved, "llm": explanation}


def list_diagnoses(day: date | None, limit: int) -> list[dict[str, Any]]:
    with connect_reports() as db:
        db.read_only = True
        return list_runs(db, day, limit)


def get_diagnosis(run_id: int) -> dict[str, Any] | None:
    with connect_reports() as db:
        return read_run(db, run_id)



def read_saved_diagnosis(run_id: int) -> dict[str, Any]:
    report = get_diagnosis(run_id)
    if report is None:
        raise RuntimeError(f"Could not retrieve diagnosis {run_id}.")
    return report
