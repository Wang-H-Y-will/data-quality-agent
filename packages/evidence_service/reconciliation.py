"""Compare published DAU with the matching cleaned user population."""

from typing import Any

from psycopg import Connection

from packages.agent.cleaning_diagnosis import includes_cutoff, metric_definition, rule_issue
from packages.tools.queries import Evidence, clean_report_counts


def _comparison_issue(batch: dict[str, Any]) -> str | None:
    if batch["clean_run_id"] is None:
        return "缺少当天日报实际使用的清洗批次"
    scope = batch["metric_scope"]
    if metric_definition(scope) is None:
        return "缺少可核对的当天日报口径"
    rule = batch["rule_snapshot"]
    if issue := rule_issue(rule, batch["cutoff"], includes_cutoff(scope)):
        return issue
    if set(rule["event_kinds"]) != set(scope["event_kinds"]):
        return "清洗规则与日报的有效事件类型不一致，清洗明细无法按事件类型重新筛选"
    return None


def reconcile_report(db: Connection, day: str, batch: dict[str, Any]) -> Evidence:
    issue = _comparison_issue(batch)
    clean_id = None if issue else batch["clean_run_id"]
    sources = [] if issue else batch["metric_scope"]["sources"]
    evidence = clean_report_counts(db, day, clean_id, sources)
    row = evidence["rows"][0]

    if not issue:
        recorded_rows = batch["clean_output_rows"]
        actual_rows = row["clean_batch_rows"]
        if recorded_rows is not None and actual_rows != recorded_rows:
            issue = "清洗批次的明细行数与产出留痕不一致"
        elif recorded_rows is None and actual_rows == 0:
            issue = "清洗明细为空，批次没有产出行数可供核对"

    row.update(report_dau=batch["dau"], reason=issue)
    if issue:
        row.update(status="unavailable", clean_dau=None, report_minus_clean=None)
    else:
        difference = row["report_dau"] - row["clean_dau"]
        row.update(status="mismatch" if difference else "matched", report_minus_clean=difference)
    return evidence
