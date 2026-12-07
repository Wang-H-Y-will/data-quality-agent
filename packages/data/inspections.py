"""Reserve one report row per automatic inspection target."""

from datetime import date
from uuid import UUID, uuid4

from psycopg import Connection


def find_active_inspection(db: Connection, key: str) -> int | None:
    row = db.execute("""
        SELECT id FROM diagnosis_runs WHERE inspection_key = %s
        AND (status = 'completed' OR (status = 'running' AND inspection_until > now()))
    """, (key,)).fetchone()
    return row[0] if row else None


def reserve_inspection(
    db: Connection, day: date, key: str, *, lease_seconds: int,
) -> tuple[int, UUID | None]:
    token = uuid4()
    created = db.execute("""
        INSERT INTO diagnosis_runs
            (day, status, started_at, inspection_key, inspection_token, inspection_until)
        VALUES (%s, 'running', now(), %s, %s, now() + make_interval(secs => %s))
        ON CONFLICT (inspection_key) DO NOTHING
        RETURNING id
    """, (day, key, token, lease_seconds)).fetchone()
    if created:
        return created[0], token

    reclaimed = db.execute("""
        UPDATE diagnosis_runs
        SET status = 'running', started_at = now(), finished_at = NULL, error_detail = NULL,
            inspection_token = %s, inspection_until = now() + make_interval(secs => %s)
        WHERE inspection_key = %s
            AND (status = 'failed' OR (status = 'running' AND inspection_until <= now()))
        RETURNING id
    """, (token, lease_seconds, key)).fetchone()
    if reclaimed:
        return reclaimed[0], token

    existing = db.execute(
        "SELECT id FROM diagnosis_runs WHERE inspection_key = %s", (key,),
    ).fetchone()
    return existing[0], None
