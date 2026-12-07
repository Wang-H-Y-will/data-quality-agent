"""Project PostgreSQL connections and reusable schema."""

import os
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = Path(__file__).with_name("schema.postgresql.sql")
REPORT_SCHEMA = Path(__file__).with_name("diagnosis_schema.postgresql.sql")


def connect_reports() -> psycopg.Connection:
    dsn = os.getenv("DQ_REPORT_DATABASE_URL")
    if not dsn:
        raise psycopg.OperationalError("诊断记录库未配置。")
    return psycopg.connect(dsn, connect_timeout=5, options="-c timezone=UTC")


def connect() -> psycopg.Connection:
    dsn = os.getenv("DQ_DATABASE_URL")
    if dsn:
        return psycopg.connect(dsn, connect_timeout=5, options="-c timezone=UTC")
    return connect_local("data_quality_agent")


def connect_local(database: str, *, autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1", port=55434, dbname=database, user="dq_admin",
        passfile=os.getenv("DQ_ADMIN_PASSFILE") or (ROOT / ".runtime" / "pgpass.conf").as_posix(),
        connect_timeout=5, options="-c timezone=UTC", autocommit=autocommit,
    )


def create_schema(db: psycopg.Connection, *, temporary: bool = False) -> None:
    ddl = SCHEMA.read_text(encoding="utf-8") + "\n" + REPORT_SCHEMA.read_text(encoding="utf-8")
    if temporary:
        db.execute("SET LOCAL search_path TO pg_temp, public")
        ddl = ddl.replace("CREATE TABLE", "CREATE TEMP TABLE")
        ddl = ddl.replace("CREATE OR REPLACE VIEW", "CREATE OR REPLACE TEMP VIEW")
    else:
        db.execute("SET LOCAL search_path TO public")
    db.execute(ddl)


def create_report_schema(db: psycopg.Connection) -> None:
    db.execute(REPORT_SCHEMA.read_text(encoding="utf-8"))


if __name__ == "__main__":
    with connect() as db:
        create_schema(db)
    print("PostgreSQL schema is ready.")
