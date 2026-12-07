"""Provision dedicated local evidence and report roles for the demo."""

import os

from psycopg import sql
from psycopg.types.json import Jsonb

from packages.cli.seed_demo import DEMO_DATABASE
from packages.data.diagnosis_runs import read_run
from packages.data.postgres import connect_local, create_report_schema

REPORT_DATABASE = "data_quality_agent_reports"
EVIDENCE_ROLE = "dq_evidence_reader"
REPORT_ROLE = "dq_diagnosis_writer"


def _login(admin, name: str, password: str) -> None:
    exists = admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    verb = sql.SQL("ALTER") if exists else sql.SQL("CREATE")
    admin.execute(sql.SQL(
        "{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}"
    ).format(verb, sql.Identifier(name), sql.Literal(password)))


def _copy_history(source, target) -> None:
    if source.execute("SELECT to_regclass('public.diagnosis_runs')").fetchone()[0] is None:
        return
    target.execute("LOCK TABLE diagnosis_runs IN SHARE ROW EXCLUSIVE MODE")
    ids = source.execute("SELECT id FROM diagnosis_runs WHERE status <> 'running' ORDER BY id").fetchall()
    for (run_id,) in ids:
        report = read_run(source, run_id)
        inserted = target.execute("""
            INSERT INTO diagnosis_runs (
                id, day, status, started_at, finished_at, finding, baseline_dau, report_dau,
                drop_percent, summary, error_detail, llm_explanation
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
        """, (
            run_id, report["day"], report["status"], report["started_at"], report["finished_at"],
            report["finding"], report["baseline_dau"], report["report_dau"], report["drop_percent"],
            report["summary"], report["error_detail"], Jsonb(report["llm"]) if report["llm"] else None,
        ))
        if inserted.rowcount:
            with target.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO diagnosis_evidence
                        (run_id, evidence_id, position, sql_text, parameters_json, rows_json)
                    VALUES (%s, %s, %s, '', '[]'::jsonb, %s)
                """, [
                    (run_id, item["id"], item["position"], Jsonb(item["rows"]))
                    for item in report["evidence"]
                ])
    target.execute("""
        SELECT setval('diagnosis_runs_id_seq', GREATEST(
            (SELECT last_value FROM diagnosis_runs_id_seq),
            COALESCE((SELECT MAX(id) FROM diagnosis_runs), 1)
        )) WHERE EXISTS (SELECT 1 FROM diagnosis_runs)
    """)


def configure(*, migrate_history: bool = False) -> None:
    evidence_password = os.environ["DQ_EVIDENCE_DB_PASSWORD"]
    report_password = os.environ["DQ_REPORT_DB_PASSWORD"]
    if min(len(evidence_password), len(report_password)) < 16 or evidence_password == report_password:
        raise ValueError("Use two distinct database passwords of at least 16 characters.")
    with connect_local("postgres", autocommit=True) as admin:
        business_exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (DEMO_DATABASE,)
        ).fetchone()
        if not business_exists:
            raise RuntimeError("Create the business demo database with packages.cli.seed_demo first.")
        reports_exist = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (REPORT_DATABASE,)
        ).fetchone()
        if not reports_exist:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(REPORT_DATABASE)))

        _login(admin, EVIDENCE_ROLE, evidence_password)
        _login(admin, REPORT_ROLE, report_password)
        for database, role in ((DEMO_DATABASE, EVIDENCE_ROLE), (REPORT_DATABASE, REPORT_ROLE)):
            name = sql.Identifier(database)
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(name, sql.Identifier(role)))

    with connect_local(DEMO_DATABASE) as db:
        grant_evidence_access(db)

    with connect_local(REPORT_DATABASE) as db:
        create_report_schema(db)
        if migrate_history:
            with connect_local(DEMO_DATABASE) as source:
                source.read_only = True
                _copy_history(source, db)

        grant_report_access(db)


def grant_evidence_access(db) -> None:
    db.execute(sql.SQL("""
        GRANT USAGE ON SCHEMA public TO {reader};
        GRANT SELECT (id, day, stage, status, upstream_run_id, rule_snapshot, output_rows)
            ON pipeline_runs TO {reader};
        GRANT SELECT (day, dau, cutoff, pipeline_run_id, metric_scope) ON dau_daily TO {reader};
        GRANT SELECT (day, user_id, source, kind, received_at, pipeline_run_id) ON raw_events TO {reader};
        GRANT SELECT (day, user_id, source, pipeline_run_id) ON clean_events TO {reader};
        GRANT SELECT (day, user_id, source, kind, received_at, pipeline_run_id) ON active_events TO {reader};
    """).format(reader=sql.Identifier(EVIDENCE_ROLE)))


def grant_report_access(db) -> None:
    db.execute(sql.SQL("""
        GRANT USAGE ON SCHEMA public TO {writer};
        GRANT SELECT, INSERT, UPDATE ON
            diagnosis_runs, diagnosis_evidence, diagnosis_followup_turns TO {writer};
        GRANT USAGE, SELECT ON SEQUENCE
            diagnosis_runs_id_seq, diagnosis_followup_turns_id_seq TO {writer};
    """).format(writer=sql.Identifier(REPORT_ROLE)))


def upgrade_report_schema() -> None:
    with connect_local(REPORT_DATABASE) as db:
        create_report_schema(db)
        grant_report_access(db)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--migrate-history", action="store_true", help="Import safe evidence from old demo reports.")
    mode.add_argument("--upgrade-reports", action="store_true", help="Upgrade an existing local report database.")
    args = parser.parse_args()
    if args.upgrade_reports:
        upgrade_report_schema()
        print("Local report database schema is ready.")
    else:
        configure(migrate_history=args.migrate_history)
        print("Local evidence and report roles are ready.")

