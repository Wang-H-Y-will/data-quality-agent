"""Build reproducible DAU sample data."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from psycopg import Connection
from psycopg.types.json import Jsonb

from packages.data.postgres import create_schema

DAY = date(2026, 12, 2)
CASES = (
    "late-arrival", "filter-loss", "filter-loss-no-rule", "web-only",
    "report-mismatch", "activity-drop", "healthy",
)
ACTIVE_KINDS = ["login", "task_created", "commented"]
SOURCES = ["web", "mobile"]
RawEvent = tuple[date, str, str, str, datetime]


def seed_database(db: Connection, case: str) -> None:
    if case not in CASES:
        raise ValueError(f"Unknown demo case: {case}")
    create_schema(db, temporary=True)
    populate_sample(db, case)
    db.commit()


@dataclass(frozen=True)
class SampleDay:
    day: date
    case: str = "healthy"
    web_users: int = 60
    mobile_users: int = 40


def populate_sample(db: Connection, case: str) -> None:
    """Keep the original seven historical dates and single test case."""
    days = [SampleDay(DAY + timedelta(days=offset)) for offset in range(-7, 0)]
    days.append(SampleDay(DAY, case, mobile_users=0 if case == "activity-drop" else 40))
    populate_days(db, days)


def populate_days(
    db: Connection, days: list[SampleDay], *, daily_events: dict[date, list[RawEvent]] | None = None,
) -> dict[date, tuple[int, ...]]:
    """Process event, cleaning and reporting batches in the caller's transaction."""
    by_received_day = defaultdict(list)
    for sample in days:
        records = _day_events(sample) if daily_events is None else daily_events[sample.day]
        for event in records:
            by_received_day[event[-1].date()].append(event)
    ingest_ids = {
        received_day: _ingest_day(db, received_day, records)
        for received_day, records in sorted(by_received_day.items())
    }
    publications = {}
    for sample in days:
        day, case = sample.day, sample.case
        cutoff = _midnight(day + timedelta(days=1))
        clean_id, cleaned_at = _clean_day(db, day, case, ingest_ids[day], cutoff)
        if case == "missing-report":
            publications[day] = ()
        elif case == "republished":
            original = _publish_day(db, day, "report-mismatch", clean_id, cutoff, cleaned_at)
            db.execute("DELETE FROM dau_daily WHERE day = %s", (day,))
            corrected = _publish_day(db, day, "healthy", clean_id, cutoff, cleaned_at + timedelta(minutes=2))
            publications[day] = (original, corrected)
        else:
            publications[day] = (_publish_day(db, day, case, clean_id, cutoff, cleaned_at),)
    return publications


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, timezone.utc)


def _record_run(db, day, stage, start, end, *, upstream=None, rule=None, output_rows=None):
    return db.execute("""
        INSERT INTO pipeline_runs
            (day, stage, status, started_at, finished_at, upstream_run_id, rule_snapshot, output_rows)
        VALUES (%s, %s, 'succeeded', %s, %s, %s, %s, %s)
        RETURNING id
    """, (day, stage, start, end, upstream, Jsonb(rule) if rule else None, output_rows)).fetchone()[0]


def _day_events(sample: SampleDay) -> list[RawEvent]:
    day, case = sample.day, sample.case
    noon = _midnight(day) + timedelta(hours=12)
    afternoon = noon + timedelta(hours=3)
    late_at = _midnight(day + timedelta(days=1)) + timedelta(hours=3)

    active_users = sample.web_users + sample.mobile_users
    records = []
    for user_id in range(1, active_users + 1):
        source = "web" if user_id <= sample.web_users else "mobile"
        is_late = case == "late-arrival" and source == "mobile"
        records.append((day, str(user_id), source, "login", late_at if is_late else noon))
    records.extend([
        (day, "1", "web", "commented", afternoon),
        (day, str(max(101, active_users + 1)), "web", "background_sync", afternoon),
    ])
    return records


def _ingest_day(db, day, records):
    start, end = _midnight(day), _midnight(day + timedelta(days=1))
    ingest_id = _record_run(db, day, "ingest", start, end, output_rows=len(records))
    with db.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO raw_events (day, user_id, source, kind, received_at, pipeline_run_id)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, [(*record, ingest_id) for record in records])
    return ingest_id


def _clean_day(db, day, case, ingest_id, cutoff):
    excluded = ["mobile"] if case in ("filter-loss", "filter-loss-no-rule", "web-only") else []
    rule = {
        "version": "source-exclusion-v1",
        "event_kinds": ACTIVE_KINDS,
        "excluded_sources": excluded,
        "cutoff": cutoff.isoformat(),
        "cutoff_inclusive": False,
    }
    finished_at = cutoff + timedelta(minutes=1)
    clean_id = _record_run(
        db, day, "clean", cutoff, finished_at, upstream=ingest_id,
        rule=None if case == "filter-loss-no-rule" else rule,
    )
    result = db.execute("""
        INSERT INTO clean_events (day, user_id, source, pipeline_run_id)
        SELECT DISTINCT day, user_id, source, %s
        FROM raw_events
        WHERE day = %s AND pipeline_run_id = %s AND received_at < %s
          AND kind = ANY(%s::text[]) AND source <> ALL(%s::text[])
    """, (clean_id, day, ingest_id, cutoff, rule["event_kinds"], rule["excluded_sources"]))
    db.execute("UPDATE pipeline_runs SET output_rows = %s WHERE id = %s", (result.rowcount, clean_id))
    return clean_id, finished_at


def _publish_day(db, day, case, clean_id, cutoff, started_at):
    publish_id = _record_run(
        db, day, "publish", started_at, started_at + timedelta(minutes=1),
        upstream=clean_id, output_rows=1,
    )
    report_filter = ["mobile"] if case == "report-mismatch" else []
    scope = {
        "version": "web-only-v1" if case == "web-only" else "web-mobile-v1",
        "event_kinds": ACTIVE_KINDS,
        "sources": ["web"] if case == "web-only" else SOURCES,
        "cutoff_inclusive": False,
    }
    db.execute("""
        INSERT INTO dau_daily (day, dau, cutoff, pipeline_run_id, metric_scope)
        SELECT %s, COUNT(DISTINCT user_id), %s, %s, %s
        FROM clean_events WHERE day = %s AND pipeline_run_id = %s AND source <> ALL(%s::text[])
    """, (day, cutoff, publish_id, Jsonb(scope), day, clean_id, report_filter))
    return publish_id
