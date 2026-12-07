"""Read published batch lineage and reconcile its user sets."""

from psycopg import Connection

from packages.tools.queries import Evidence, query


def report_lineage(db: Connection, day: str) -> Evidence:
    return query(db, "report_lineage", """
        SELECT d.dau, d.cutoff, d.metric_scope, d.pipeline_run_id AS recorded_publish_id,
               p.id AS publish_run_id, c.id AS clean_run_id, i.id AS ingest_run_id,
               c.rule_snapshot, c.output_rows AS clean_output_rows, i.output_rows AS ingest_output_rows
        FROM dau_daily d
        LEFT JOIN pipeline_runs p ON p.id = d.pipeline_run_id
            AND p.day = d.day AND p.stage = 'publish' AND p.status = 'succeeded'
        LEFT JOIN pipeline_runs c ON c.id = p.upstream_run_id
            AND c.day = d.day AND c.stage = 'clean' AND c.status = 'succeeded'
        LEFT JOIN pipeline_runs i ON i.id = c.upstream_run_id
            AND i.day = d.day AND i.stage = 'ingest' AND i.status = 'succeeded'
        WHERE d.day = %s
    """, day)


def cleaning_user_diff(
    db: Connection, day: str, cutoff: str, ingest_id: int, clean_id: int,
    event_kinds: list[str], sources: list[str], *, cutoff_inclusive: bool = True,
) -> Evidence:
    operator = "<=" if cutoff_inclusive else "<"
    return query(db, "cleaning_user_diff", f"""
        WITH eligible AS (
            SELECT DISTINCT user_id, source FROM raw_events
            WHERE day = %s AND pipeline_run_id = %s AND received_at {operator} %s
              AND kind = ANY(%s::text[]) AND source = ANY(%s::text[])
        ), cleaned AS (
            SELECT user_id FROM clean_events WHERE day = %s AND pipeline_run_id = %s
        ), missing AS (
            SELECT user_id FROM eligible EXCEPT SELECT user_id FROM cleaned
        ), extra AS (
            SELECT user_id FROM cleaned EXCEPT SELECT user_id FROM eligible
        ), missing_events AS (
            SELECT user_id, source FROM eligible JOIN missing USING (user_id)
        ), missing_by_source AS (
            SELECT source, COUNT(*) AS missing_users FROM missing_events GROUP BY source
        )
        SELECT
            (SELECT COUNT(*) FROM raw_events WHERE pipeline_run_id = %s) AS ingest_rows,
            (SELECT COUNT(DISTINCT user_id) FROM eligible) AS expected_dau,
            (SELECT COUNT(DISTINCT user_id) FROM cleaned) AS clean_dau,
            (SELECT COUNT(*) FROM cleaned) AS clean_rows,
            (SELECT COUNT(*) FROM missing) AS missing_users,
            (SELECT COUNT(*) FROM extra) AS extra_users,
            ARRAY(SELECT source FROM missing_by_source ORDER BY source) AS missing_sources,
            COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY s.source) FROM missing_by_source s),
                     '[]'::jsonb) AS missing_by_source
    """, day, ingest_id, cutoff, event_kinds, sources, day, clean_id, ingest_id)


def replay_cleaning_rule(
    db: Connection, day: str, cutoff: str, ingest_id: int, clean_id: int,
    event_kinds: list[str], excluded_sources: list[str], *, cutoff_inclusive: bool = True,
) -> Evidence:
    operator = "<=" if cutoff_inclusive else "<"
    return query(db, "replay_cleaning_rule", f"""
        WITH replayed AS (
            SELECT DISTINCT user_id FROM raw_events
            WHERE day = %s AND pipeline_run_id = %s AND received_at {operator} %s
              AND kind = ANY(%s::text[]) AND source <> ALL(%s::text[])
        ), cleaned AS (
            SELECT user_id FROM clean_events WHERE day = %s AND pipeline_run_id = %s
        )
        SELECT
            (SELECT COUNT(*) FROM replayed) AS replay_dau,
            NOT EXISTS (SELECT user_id FROM replayed EXCEPT SELECT user_id FROM cleaned)
                AND NOT EXISTS (SELECT user_id FROM cleaned EXCEPT SELECT user_id FROM replayed)
                AS matches_clean_users
    """, day, ingest_id, cutoff, event_kinds, excluded_sources, day, clean_id)
