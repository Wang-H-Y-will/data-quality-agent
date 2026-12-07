"""Import the persistent filter-loss example into the local demo database."""

from datetime import timedelta

import psycopg
from psycopg import sql

from packages.agent.workflow import diagnose
from packages.evidence_service.service import LocalEvidence
from packages.data.fixtures import DAY, populate_sample
from packages.data.postgres import connect_local, create_schema

DEMO_DATABASE = "data_quality_agent_demo"
SAMPLE_TABLES = ("raw_events", "clean_events", "dau_daily", "pipeline_runs")


def seed_demo() -> bool:
    with connect_local("postgres", autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(hashtext(%s))", (DEMO_DATABASE,))
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DEMO_DATABASE,)).fetchone()
        if not exists:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DEMO_DATABASE)))

    with connect_local(DEMO_DATABASE) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (DEMO_DATABASE,))
        create_schema(db)
        first_day = DAY - timedelta(days=7)
        already_present = any(
            db.execute(
                sql.SQL("SELECT 1 FROM {} WHERE day BETWEEN %s AND %s LIMIT 1").format(sql.Identifier(table)),
                (first_day, DAY),
            ).fetchone()
            for table in SAMPLE_TABLES
        )
        if not already_present:
            populate_sample(db, "filter-loss")

        result = diagnose(LocalEvidence(db), DAY.isoformat())
        diff = next(
            (item["rows"][0] for item in result["evidence"] if item["id"] == "cleaning_user_diff"), {}
        )
        if (
            result["finding"] != "cleaning_rule_misfilter"
            or [row["dau"] for row in result["evidence"][0]["rows"]] != [100] * 7 + [60]
            or diff.get("missing_users") != 40
        ):
            raise RuntimeError(f"{DEMO_DATABASE} 的样例日期范围内数据与 filter-loss 预期不符。")
        return not already_present


def main() -> int:
    try:
        inserted = seed_demo()
    except psycopg.OperationalError:
        print("无法连接本地 PostgreSQL，请先启动项目数据库服务。")
        return 1
    except RuntimeError as exc:
        print(exc)
        return 1
    status = "已导入" if inserted else "已验证现有"
    print(f"{status}持久化样例 {DEMO_DATABASE}/{DAY}。前七天均为 100 人，目标日为 60 人，确认少计 40 人。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
