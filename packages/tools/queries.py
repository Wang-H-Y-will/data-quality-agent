"""Parameterized read-only queries. Each result carries its evidence."""

from datetime import date, datetime, timezone
from typing import Any, TypedDict

from psycopg import Connection


class Evidence(TypedDict):
    id: str
    sql: str
    parameters: tuple[Any, ...]
    rows: list[dict[str, Any]]


def _json_value(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    return value


def query(db: Connection, name: str, sql: str, *parameters: Any) -> Evidence:
    with db.cursor() as cursor:
        cursor.execute(sql, parameters)
        columns = [column.name for column in cursor.description]
        rows = [dict(zip(columns, map(_json_value, row))) for row in cursor]
    return {
        "id": name,
        "sql": sql.strip(),
        "parameters": parameters,
        "rows": rows,
    }


def report_window(db: Connection, start_day: str, day: str) -> Evidence:
    return query(db, "report_window", """
        SELECT day, dau, cutoff, metric_scope FROM dau_daily
        WHERE day BETWEEN %s AND %s ORDER BY day
    """, start_day, day)


def clean_report_counts(db: Connection, day: str, clean_id: int | None, sources: list[str]) -> Evidence:
    return query(db, "report_reconciliation", """
        WITH target AS (
            SELECT %s::date AS day, %s::bigint AS clean_run_id, %s::text[] AS sources
        )
        SELECT CASE WHEN t.clean_run_id IS NOT NULL THEN COUNT(c.user_id) END AS clean_batch_rows,
               CASE WHEN t.clean_run_id IS NOT NULL THEN
                   COUNT(DISTINCT c.user_id) FILTER (WHERE c.source = ANY(t.sources))
               END AS clean_dau
        FROM target t
        LEFT JOIN clean_events c ON c.day = t.day AND c.pipeline_run_id = t.clean_run_id
        GROUP BY t.clean_run_id
    """, day, clean_id, sources)


LAYER_INPUTS = """
    WITH target AS (
        SELECT %s::date AS day, %s::timestamptz AS cutoff,
               %s::bigint AS ingest_run_id, %s::bigint AS clean_run_id, %s::boolean AS cutoff_inclusive
    ), raw_layer AS (
        SELECT a.user_id, a.source,
               (a.received_at < t.cutoff OR (t.cutoff_inclusive AND a.received_at = t.cutoff)) AS on_time,
               (t.ingest_run_id IS NULL OR a.pipeline_run_id IS NOT DISTINCT FROM t.ingest_run_id)
                   AS in_report_batch
        FROM active_events a JOIN target t USING (day)
    ), clean_layer AS (
        SELECT c.user_id, c.source
        FROM clean_events c JOIN target t USING (day)
        WHERE t.clean_run_id IS NULL OR c.pipeline_run_id = t.clean_run_id
    )
"""


def layer_counts(
    db: Connection, day: str, cutoff: str, ingest_id: int | None = None, clean_id: int | None = None,
    *, cutoff_inclusive: bool = True,
) -> Evidence:
    return query(db, "layer_counts", LAYER_INPUTS + """
        SELECT
            (SELECT COUNT(DISTINCT user_id) FROM raw_layer WHERE in_report_batch OR NOT on_time) AS raw_all,
            (SELECT COUNT(DISTINCT user_id) FROM raw_layer WHERE in_report_batch AND on_time) AS raw_at_cutoff,
            (SELECT COUNT(DISTINCT user_id) FROM clean_layer) AS clean,
            (SELECT dau FROM dau_daily JOIN target USING (day)) AS report
    """, day, cutoff, ingest_id, clean_id, cutoff_inclusive)


def source_counts(
    db: Connection, day: str, cutoff: str, ingest_id: int | None = None, clean_id: int | None = None,
    *, cutoff_inclusive: bool = True,
) -> Evidence:
    return query(db, "source_counts", LAYER_INPUTS + """
        SELECT source, 'raw_all' AS layer, COUNT(DISTINCT user_id) AS dau
        FROM raw_layer WHERE in_report_batch OR NOT on_time GROUP BY source
        UNION ALL
        SELECT source, 'raw_at_cutoff', COUNT(DISTINCT user_id)
        FROM raw_layer WHERE in_report_batch AND on_time GROUP BY source
        UNION ALL
        SELECT source, 'clean', COUNT(DISTINCT user_id)
        FROM clean_layer GROUP BY source
        ORDER BY source, layer
    """, day, cutoff, ingest_id, clean_id, cutoff_inclusive)
