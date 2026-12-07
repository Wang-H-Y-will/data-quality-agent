"""Seed the separate local 42-day evaluation databases and export their manifest."""

import argparse
import json
from pathlib import Path

from psycopg import Connection, OperationalError, sql
from psycopg.types.json import Jsonb

from packages.cli.configure_evidence import (
    EVIDENCE_ROLE, REPORT_ROLE, grant_evidence_access, grant_report_access,
)
from packages.data.postgres import ROOT, SCHEMA, connect_local, create_report_schema
from packages.data.timeline_fixtures import FORMAT_VERSION, SEED, START_DAY, populate_timeline

TIMELINE_DATABASE = "data_quality_agent_timeline_v2_demo"
TIMELINE_REPORTS = "data_quality_agent_timeline_v2_reports"
DEFAULT_MANIFEST = ROOT / "docs" / "demo-timeline-v2-manifest.json"
SAMPLE_TABLES = ("pipeline_runs", "raw_events", "clean_events", "dau_daily")


def _prepare_databases() -> set[str]:
    pairs = ((TIMELINE_DATABASE, EVIDENCE_ROLE), (TIMELINE_REPORTS, REPORT_ROLE))
    with connect_local("postgres", autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(hashtext(%s))", (TIMELINE_DATABASE,))
        roles = {row[0] for row in admin.execute(
            "SELECT rolname FROM pg_roles WHERE rolname IN (%s, %s)", (EVIDENCE_ROLE, REPORT_ROLE),
        )}
        for database, role in pairs:
            name = sql.Identifier(database)
            if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,)).fetchone():
                admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
            if role in roles:
                admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(name, sql.Identifier(role)))
    return roles


def import_timeline(db: Connection) -> tuple[dict, bool]:
    db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (TIMELINE_DATABASE,))
    db.execute(SCHEMA.read_text(encoding="utf-8"))
    db.execute("""
        CREATE TABLE IF NOT EXISTS timeline_fixture_manifest (
            id BOOLEAN PRIMARY KEY CHECK (id),
            manifest JSONB NOT NULL
        )
    """)
    existing = db.execute("SELECT manifest FROM timeline_fixture_manifest WHERE id").fetchone()
    if existing:
        manifest = existing[0]
        if (manifest["version"], manifest["seed"], manifest["start_day"]) != (
            FORMAT_VERSION, SEED, START_DAY.isoformat(),
        ):
            raise RuntimeError("现有评测库与本版样例配置不同，请为另一套数据使用独立数据库。")
        return manifest, False

    if any(db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))).fetchone()
           for table in SAMPLE_TABLES):
        raise RuntimeError("评测业务库已有数据，且没有样例清单，无法安全初始化。")

    manifest = populate_timeline(db)
    db.execute("INSERT INTO timeline_fixture_manifest VALUES (true, %s)", (Jsonb(manifest),))
    return manifest, True


def seed_timeline_demo() -> tuple[dict, bool]:
    roles = _prepare_databases()
    with connect_local(TIMELINE_DATABASE) as db:
        manifest, inserted = import_timeline(db)
        if EVIDENCE_ROLE in roles:
            grant_evidence_access(db)
    with connect_local(TIMELINE_REPORTS) as db:
        create_report_schema(db)
        if REPORT_ROLE in roles:
            grant_report_access(db)
    return manifest, inserted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Write the evaluation manifest to this JSON file.")
    args = parser.parse_args()
    try:
        manifest, inserted = seed_timeline_demo()
    except OperationalError:
        print("无法连接本地 PostgreSQL，请先启动项目数据库服务。")
        return 1
    except RuntimeError as exc:
        print(exc)
        return 1

    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    action = "已导入" if inserted else "已复用"
    print(f"{action} {TIMELINE_DATABASE}，{manifest['start_day']} 至 {manifest['end_day']}，共 {len(manifest['days'])} 个统计日。")
    print(f"独立报告库 {TIMELINE_REPORTS}。")
    print(f"评测清单 {args.manifest.resolve()}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
