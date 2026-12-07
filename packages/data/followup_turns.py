"""Store report conversations and claim pending turns atomically."""

from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from packages.agent.followup.contracts import FollowupResponse

_PUBLIC = """
    id, run_id, request_id, question, status, result_status, answer,
    evidence_ids, error_code, created_at
"""


def list_turns(db: Connection, run_id: int) -> list[dict]:
    with db.cursor(row_factory=dict_row) as cursor:
        turns = cursor.execute(f"""
            SELECT {_PUBLIC} FROM diagnosis_followup_turns
            WHERE run_id = %s ORDER BY id
        """, (run_id,)).fetchall()
    if turns and turns[-1]["status"] == "failed":
        turns[-1]["can_retry"] = True
    return turns


def submit_turn(
    db: Connection, run_id: int, request_id: UUID, question: str, refusal: str | None = None,
) -> dict:
    # Keep sequence order and transaction commit order aligned within one report.
    db.execute("SELECT id FROM diagnosis_runs WHERE id = %s FOR NO KEY UPDATE", (run_id,))
    with db.cursor(row_factory=dict_row) as cursor:
        turn = cursor.execute(f"""
            INSERT INTO diagnosis_followup_turns
                (run_id, request_id, question, status, result_status, answer, finished_at)
            VALUES (%s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)
            ON CONFLICT (run_id, request_id) DO NOTHING RETURNING {_PUBLIC}
        """, (
            run_id, request_id, question, "completed" if refusal else "queued",
            "out_of_scope" if refusal else None, refusal, bool(refusal),
        )).fetchone()
        if turn is None:
            turn = cursor.execute(f"""
                SELECT {_PUBLIC} FROM diagnosis_followup_turns WHERE run_id = %s AND request_id = %s
            """, (run_id, request_id)).fetchone()
    return turn


def retry_turn(db: Connection, run_id: int, turn_id: int) -> dict | None:
    db.execute("SELECT id FROM diagnosis_runs WHERE id = %s FOR NO KEY UPDATE", (run_id,))
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            UPDATE diagnosis_followup_turns SET
                status = 'queued', attempts = 0, error_code = NULL, finished_at = NULL
            WHERE id = %s AND run_id = %s AND status = 'failed'
                AND NOT EXISTS (
                    SELECT 1 FROM diagnosis_followup_turns WHERE run_id = %s AND id > %s
                )
        """, (turn_id, run_id, run_id, turn_id))
        return cursor.execute(f"""
            SELECT {_PUBLIC} FROM diagnosis_followup_turns WHERE id = %s AND run_id = %s
        """, (turn_id, run_id)).fetchone()


def claim_turn(db: Connection, *, lease_seconds: int, max_attempts: int) -> dict | None:
    with db.cursor(row_factory=dict_row) as cursor:
        while True:
            turn = cursor.execute("""
                SELECT t.id, t.run_id, t.question, t.attempts
                FROM diagnosis_followup_turns t
                WHERE (t.status = 'queued' OR (t.status = 'running' AND t.lease_until <= now()))
                    AND NOT EXISTS (
                        SELECT 1 FROM diagnosis_followup_turns earlier
                        WHERE earlier.run_id = t.run_id AND earlier.id < t.id
                            AND earlier.status IN ('queued', 'running')
                    )
                ORDER BY t.id LIMIT 1 FOR UPDATE OF t SKIP LOCKED
            """).fetchone()
            if turn is None:
                return None
            if turn["attempts"] < max_attempts:
                break
            cursor.execute("""
                UPDATE diagnosis_followup_turns
                SET status = 'failed', error_code = 'attempts_exhausted', finished_at = now(),
                    lease_until = NULL, claim_token = NULL
                WHERE id = %s
            """, (turn["id"],))
        token = uuid4()
        cursor.execute("""
            UPDATE diagnosis_followup_turns
            SET status = 'running', attempts = attempts + 1,
                lease_until = now() + make_interval(secs => %s), claim_token = %s
            WHERE id = %s
        """, (lease_seconds, token, turn["id"]))
    return {**turn, "claim_token": token}


def previous_context(db: Connection, run_id: int, turn_id: int) -> dict | None:
    previous = db.execute("""
        SELECT context_after FROM diagnosis_followup_turns
        WHERE run_id = %s AND id < %s AND context_after IS NOT NULL
        ORDER BY id DESC LIMIT 1
    """, (run_id, turn_id)).fetchone()
    return previous[0] if previous else None


def finish_turn(
    db: Connection, turn: dict, result: FollowupResponse | None = None,
) -> bool:
    context = None
    if result and result.context and result.status in {"answered", "insufficient_evidence"}:
        context = Jsonb(result.context.model_dump(mode="json"))
    updated = db.execute("""
        UPDATE diagnosis_followup_turns
        SET status = %s, result_status = %s, answer = %s, evidence_ids = %s,
            context_after = %s, error_code = %s, finished_at = now(),
            claim_token = NULL, lease_until = NULL
        WHERE id = %s AND status = 'running' AND claim_token = %s
    """, (
        "completed" if result else "failed", result.status if result else None,
        result.answer if result else None, Jsonb(result.evidence_ids if result else []),
        context, None if result else "processing_failed", turn["id"], turn["claim_token"],
    ))
    return updated.rowcount == 1
