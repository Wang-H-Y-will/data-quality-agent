"""Reconcile users first observed after a daily report's cutoff."""

from psycopg import Connection

from packages.tools.queries import Evidence, query


def late_arrival_users(
    db: Connection, day: str, cutoff: str, event_kinds: list[str], sources: list[str],
    *, cutoff_inclusive: bool,
) -> Evidence:
    on_time_operator = "<=" if cutoff_inclusive else "<"
    return query(db, "late_arrival_users", f"""
        WITH eligible AS (
            SELECT r.user_id, r.source, p.id AS ingest_run_id,
                   r.received_at {on_time_operator} %s AS on_time
            FROM raw_events r
            LEFT JOIN pipeline_runs p ON p.id = r.pipeline_run_id
                AND p.stage = 'ingest' AND p.status = 'succeeded'
            WHERE r.day = %s AND r.kind = ANY(%s::text[]) AND r.source = ANY(%s::text[])
        ), on_time_users AS (
            SELECT DISTINCT user_id FROM eligible WHERE on_time
        ), late_events AS (
            SELECT e.user_id, e.source, e.ingest_run_id
            FROM eligible e
            LEFT JOIN on_time_users o USING (user_id)
            WHERE NOT e.on_time AND o.user_id IS NULL
        ), confirmed_events AS (
            SELECT * FROM late_events WHERE ingest_run_id IS NOT NULL
        ), confirmed_users AS (
            SELECT DISTINCT user_id FROM confirmed_events
        ), missing_by_source AS (
            SELECT source, COUNT(DISTINCT user_id) AS missing_users
            FROM confirmed_events GROUP BY source
        )
        SELECT
            (SELECT COUNT(*) FROM confirmed_users) AS missing_users,
            (SELECT COUNT(DISTINCT e.user_id) FROM late_events e
             LEFT JOIN confirmed_users c USING (user_id) WHERE c.user_id IS NULL) AS unverified_users,
            COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY s.source) FROM missing_by_source s),
                     '[]'::jsonb) AS missing_by_source
    """, cutoff, day, event_kinds, sources)
