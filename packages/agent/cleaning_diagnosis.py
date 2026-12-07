"""Verify a suspected loss against the rule used by the published batch."""

from datetime import datetime
from typing import Any

from packages.evidence_service.contracts import HISTORY_DAYS, Evidence


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def includes_cutoff(scope: Any) -> bool:
    return not isinstance(scope, dict) or scope.get("cutoff_inclusive") is not False


def metric_definition(scope: Any) -> tuple[frozenset[str], frozenset[str], bool] | None:
    if (
        isinstance(scope, dict) and scope.get("version")
        and _strings(scope.get("event_kinds")) and scope["event_kinds"]
        and _strings(scope.get("sources")) and scope["sources"]
        and isinstance(scope.get("cutoff_inclusive", True), bool)
    ):
        return frozenset(scope["event_kinds"]), frozenset(scope["sources"]), includes_cutoff(scope)
    return None


def report_scope_changed(rows: list[dict[str, Any]]) -> bool:
    if len(rows) != HISTORY_DAYS + 1 or not any(row["dau"] for row in rows[:-1]):
        return False
    current = metric_definition(rows[-1]["metric_scope"])
    history = {metric_definition(row["metric_scope"]) for row in rows[:-1]}
    return current is not None and bool(history - {None, current})


def rule_issue(rule: Any, cutoff: str, cutoff_inclusive: bool) -> str | None:
    if rule is None:
        return "缺少该清洗批次的实际规则快照"
    if (
        not isinstance(rule, dict) or rule.get("version") != "source-exclusion-v1"
        or not _strings(rule.get("event_kinds")) or not rule["event_kinds"]
        or not _strings(rule.get("excluded_sources"))
        or not isinstance(rule.get("cutoff_inclusive", True), bool)
    ):
        return "规则版本或参数无法复算"
    try:
        rule_cutoff = datetime.fromisoformat(rule["cutoff"])
    except (KeyError, TypeError, ValueError):
        return "规则快照缺少有效的输入截止时间"
    if rule_cutoff != datetime.fromisoformat(cutoff):
        return "规则使用的输入截止时间与日报截止时间不同"
    if includes_cutoff(rule) != cutoff_inclusive:
        return "规则与日报对截止时刻的计入方式不同"
    return None


def verify_cleaning(
    lineage: dict[str, Any], evidence: list[Evidence], *, scope_changed: bool,
) -> tuple[str | None, str, list[Evidence]]:
    ingest_id, clean_id = lineage["ingest_run_id"], lineage["clean_run_id"]
    if ingest_id is None or clean_id is None:
        return None, "日报的发布、清洗和原始输入批次留痕不完整，无法确认清洗原因。", []

    cutoff = lineage["cutoff"]
    scope = lineage["metric_scope"]
    if metric_definition(scope) is None:
        return None, "缺少可核对的当天指标口径，无法确认清洗原因。", []

    cutoff_inclusive = includes_cutoff(scope)
    by_id = {item["id"]: item["rows"][0] for item in evidence}
    counts = by_id["cleaning_user_diff"]
    missing = counts["missing_users"]
    extra = counts["extra_users"]
    detail = f"清洗批次 {clean_id} 按当日口径应有 {counts['expected_dau']} 人，实际 {counts['clean_dau']} 人"
    if missing:
        sources = "、".join(counts["missing_sources"])
        detail += f"，缺失 {missing} 人（{sources}）"
    if extra:
        detail += f"，多计 {extra} 人"

    for stage in ("ingest", "clean"):
        recorded = lineage[f"{stage}_output_rows"]
        if recorded is not None and counts[f"{stage}_rows"] != recorded:
            return None, f"{detail}。批次明细行数与留痕不符，原因待确认。", evidence

    finding = None
    if missing and missing == extra:
        finding = "cleaning_membership_mismatch"
        detail += "，清洗名单不一致，净人数变化为 0"
    elif missing or extra:
        finding = "transform_loss"
    elif not scope_changed:
        return None, "", evidence

    rule = lineage["rule_snapshot"]
    if issue := rule_issue(rule, cutoff, cutoff_inclusive):
        return finding, f"{detail}。{issue}，原因待确认。", evidence

    excluded = rule["excluded_sources"]
    replay = by_id.get("replay_cleaning_rule")
    if replay is None:
        return finding, f"{detail}。取证服务未返回规则复算结果，原因待确认。", evidence
    if not replay["matches_clean_users"]:
        return finding, f"{detail}。规则复算与实际清洗的用户集合不一致，原因待确认。", evidence
    if counts["clean_dau"] != lineage["dau"]:
        return finding, f"{detail}。已发布日报为 {lineage['dau']} 人，需另行核对汇总差异。", evidence
    if set(rule["event_kinds"]) != set(scope["event_kinds"]) or extra:
        return finding, f"{detail}。存在额外口径差异，需继续核对各条件的影响。", evidence

    if missing and set(counts["missing_sources"]).issubset(excluded):
        summary = (
            f"日报 {lineage['dau']} 人来自发布批次 {lineage['publish_run_id']}、{detail}。"
            f"规则 {rule['version']} 排除了上述来源，复算与清洗明细逐用户一致，确认该规则使日报少计 {missing} 人。"
        )
        return "cleaning_rule_misfilter", summary, evidence

    if scope_changed and not missing and set(scope["sources"]).isdisjoint(excluded):
        summary = (
            f"{detail}。规则 {rule['version']} 的复算结果和日报均符合当日口径 {scope['version']}。"
        )
        return "metric_scope_changed", summary, evidence
    return finding, f"{detail}。目前的证据无法确认来源过滤导致日报少计。", evidence
