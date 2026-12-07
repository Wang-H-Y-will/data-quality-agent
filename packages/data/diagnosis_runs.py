"""Store diagnosis runs and their ordered evidence."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from packages.evidence_service.contracts import safe_evidence

if TYPE_CHECKING:
    from packages.agent.workflow import DiagnosisState


class InspectionClaimLost(RuntimeError):
    """Another worker holds the inspection report."""


def create_run(db: Connection, day: date) -> int:
    return db.execute("""
        INSERT INTO diagnosis_runs (day, status, started_at)
        VALUES (%s, 'running', CURRENT_TIMESTAMP)
        RETURNING id
    """, (day,)).fetchone()[0]


def complete_run(
    db: Connection, run_id: int, report: DiagnosisState, *, claim_token: UUID | None = None,
) -> None:
    with db.cursor() as cursor:
        cursor.execute("""
            UPDATE diagnosis_runs
            SET status = 'completed', finished_at = CURRENT_TIMESTAMP,
                finding = %s, baseline_dau = %s, report_dau = %s, drop_percent = %s,
                summary = %s, inspection_token = NULL, inspection_until = NULL
            WHERE id = %s AND status = 'running' AND inspection_token IS NOT DISTINCT FROM %s::uuid
        """, (
            report["finding"], report.get("baseline_dau"), report.get("report_dau"),
            report.get("drop_percent"), report["summary"], run_id, claim_token,
        ))
        if cursor.rowcount != 1:
            if claim_token is not None:
                raise InspectionClaimLost(run_id)
            raise RuntimeError("Could not complete a running diagnosis.")

        cursor.executemany("""
            INSERT INTO diagnosis_evidence
                (run_id, evidence_id, position, sql_text, parameters_json, rows_json)
            VALUES (%s, %s, %s, '', '[]'::jsonb, %s)
        """, [
            (run_id, evidence["id"], position, Jsonb(evidence["rows"]))
            for position, evidence in enumerate(safe_evidence(report["evidence"]), start=1)
        ])


def fail_run(db: Connection, run_id: int, error_detail: str, *, claim_token: UUID | None = None) -> bool:
    result = db.execute("""
        UPDATE diagnosis_runs
        SET status = 'failed', finished_at = CURRENT_TIMESTAMP, error_detail = %s,
            inspection_token = NULL, inspection_until = NULL
        WHERE id = %s AND status = 'running' AND inspection_token IS NOT DISTINCT FROM %s::uuid
    """, (error_detail, run_id, claim_token))
    return result.rowcount == 1


def save_explanation(db: Connection, run_id: int, explanation: dict[str, Any]) -> None:
    db.execute("""
        UPDATE diagnosis_runs SET llm_explanation = %s
        WHERE id = %s AND status = 'completed'
    """, (Jsonb(explanation), run_id))


def list_runs(db: Connection, day: date | None, limit: int) -> list[dict[str, Any]]:
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            SELECT id AS run_id, day, status, started_at, finding, report_dau
            FROM diagnosis_runs
            WHERE %s::date IS NULL OR day = %s
            ORDER BY id DESC
            LIMIT %s
        """, (day, day, limit))
        return cursor.fetchall()


def read_run(db: Connection, run_id: int) -> dict[str, Any] | None:
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            SELECT r.id AS run_id, r.day, r.status, r.started_at, r.finished_at,
                   r.finding, r.baseline_dau, r.report_dau, r.drop_percent,
                   r.summary, r.error_detail, r.llm_explanation AS llm,
                   COALESCE((
                       SELECT jsonb_agg(jsonb_build_object(
                           'id', e.evidence_id,
                           'position', e.position,
                           'rows', e.rows_json
                       ) ORDER BY e.position)
                       FROM diagnosis_evidence e WHERE e.run_id = r.id
                   ), '[]'::jsonb) AS evidence
            FROM diagnosis_runs r
            WHERE r.id = %s
        """, (run_id,))
        report = cursor.fetchone()
    if report is not None:
        report["evidence"] = [
            {**item, "position": position}
            for position, item in enumerate(safe_evidence(report["evidence"]), start=1)
        ]
    return report
