"""Replay all labeled dates through isolated evidence and diagnosis APIs."""

from uuid import uuid4

import httpx

from packages.cli.seed_timeline_demo import TIMELINE_DATABASE, TIMELINE_REPORTS
from packages.data.postgres import connect_local
from packages.evals.http_latency import _serve


def verify_report(expected: dict, actual: dict) -> None:
    day = expected["day"]
    for field in ("day", "finding", "baseline_dau", "report_dau"):
        if actual[field] != expected[field]:
            raise AssertionError(f"{day}: {field} expected {expected[field]!r}, got {actual[field]!r}")

    evidence = {item["id"]: item["rows"] for item in actual["evidence"]}
    for evidence_id, fields in expected["evidence"].items():
        row = (evidence.get(evidence_id) or [{}])[0]
        for field, value in fields.items():
            if row.get(field) != value:
                raise AssertionError(f"{day}: {evidence_id}.{field} expected {value!r}, got {row.get(field)!r}")

    if expected["publications"]:
        publication = expected["publications"][-1]["publish_run_id"]
        lineage = evidence["report_lineage"][0]
        if lineage["publish_run_id"] != publication:
            raise AssertionError(f"{day}: did not diagnose publication {publication}")


def replay_timeline(client: httpx.Client, manifest: dict) -> int:
    count = 0
    for row in manifest["days"]:
        if row["phase"] != "evaluation":
            continue
        target = client.get("/internal/inspections/target", params={"day": row["day"]}).raise_for_status().json()
        result = client.post("/internal/inspections", json=target).raise_for_status().json()
        if result["status"] != "completed":
            raise RuntimeError(f"{row['day']}: inspection is {result['status']}")
        stored = client.get(f"/diagnoses/{result['run_id']}").raise_for_status().json()
        if stored != result:
            raise AssertionError(f"{row['day']}: the stored report differs from the result")
        verify_report(row, stored)
        count += 1
    return count


def main() -> None:
    with connect_local(TIMELINE_DATABASE) as source, connect_local(TIMELINE_REPORTS) as reports:
        source.read_only = reports.read_only = True
        manifest = source.execute("SELECT manifest FROM timeline_fixture_manifest WHERE id").fetchone()[0]
        business_conninfo, report_conninfo = source.info.dsn, reports.info.dsn

    token = uuid4().hex
    with _serve("packages.evidence_service.app:app", {
        "DQ_BUSINESS_DATABASE_URL": business_conninfo, "DQ_EVIDENCE_TOKEN": token,
    }, "/internal/evidence/precheck", 405) as evidence, _serve("packages.api.app:app", {
        "DQ_REPORT_DATABASE_URL": report_conninfo, "DQ_EVIDENCE_TOKEN": token,
        "DQ_EVIDENCE_URL": str(evidence.base_url), "DQ_DISABLE_LLM": "1",
    }, "/openapi.json", 200) as agent:
        count = replay_timeline(agent, manifest)
    print(f"{count} 个评测日通过，诊断结果、证据和回查报告均与清单一致。")


if __name__ == "__main__":
    main()
