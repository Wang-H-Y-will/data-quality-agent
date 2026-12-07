"""Build model-selectable statements and link them to the report evidence."""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from packages.ai.model_input import ModelReport, NonEmptyText


@dataclass(frozen=True)
class ReportFact:
    text: str
    evidence_ids: tuple[str, ...]
    required: bool


class FactSelection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    fact_ids: list[NonEmptyText] = Field(min_length=1, max_length=4)


def _number(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def report_facts(report: ModelReport) -> dict[str, ReportFact]:
    evidence = {item.id: item.rows[0] if item.rows else None for item in report.evidence}
    facts: dict[str, ReportFact] = {}

    def add(fact_id: str, text: str, *evidence_ids: str, required: bool = False) -> None:
        citations = tuple(item for item in evidence_ids if item in evidence)
        if citations:
            facts[fact_id] = ReportFact(text, citations, required)

    if report.report_dau is None:
        add("missing_report", "当天没有日报记录，请核对报表发布任务。", "report_window", required=True)
    else:
        add("published_dau", f"当天已发布日报的日活为 {report.report_dau} 人。", "report_window")

    reconciliation = evidence.get("report_reconciliation")
    triggers = (reconciliation.trigger_reasons or []) if reconciliation else []
    if "scope_changed" in triggers or report.finding == "metric_scope_changed":
        add(
            "scope_changed", "当天与历史日报的统计口径不同，降幅须按同一口径重算。",
            "report_window", "report_reconciliation", required=True,
        )
    elif report.baseline_dau is not None and report.drop_percent is not None:
        change = -report.drop_percent or 0
        add(
            "historical_change",
            f"前七天平均日活为 {_number(report.baseline_dau)} 人，日报相对基线变化 {_number(change)}%。",
            "report_window",
        )
    elif report.report_dau is not None:
        add("baseline_unavailable", "当前缺少可比的历史基线，无法计算降幅。", "report_window", required=True)

    if "historical_drop_near_threshold" in triggers:
        add(
            "historical_drop_near_threshold", "日报降幅接近 20% 告警阈值，本次已触发详细排查。",
            "report_reconciliation", required=True,
        )

    if reconciliation and reconciliation.status == "mismatch":
        delta = reconciliation.report_minus_clean
        if delta and reconciliation.report_dau is not None and reconciliation.clean_dau is not None:
            direction = "多" if delta > 0 else "少"
            add(
                "publication_difference",
                f"按日报口径复算清洗名单为 {reconciliation.clean_dau} 人，日报发布 {reconciliation.report_dau} 人，"
                f"日报{direction}计 {abs(delta)} 人。具体发布原因待确认。",
                "report_reconciliation", required=True,
            )
    elif reconciliation and reconciliation.status == "unavailable":
        reason = reconciliation.reason or "缺少可核对的对账证据"
        add("reconciliation_unavailable", f"当天对账待确认，{reason}。", "report_reconciliation", required=True)

    layers = evidence.get("layer_counts")
    if layers and None not in (layers.raw_all, layers.raw_at_cutoff, layers.clean, layers.report):
        add(
            "layer_counts",
            f"最终收到的原始、截点前原始、清洗后和已发布人数依次为 "
            f"{layers.raw_all}、{layers.raw_at_cutoff}、{layers.clean}、{layers.report} 人。",
            "layer_counts",
        )
    if report.finding == "raw_activity_drop" and report.drop_percent and report.drop_percent > 0:
        add(
            "raw_activity_drop", "下降在原始层已可见，仍需区分实际活跃减少与事件上报遗漏。",
            "layer_counts", "report_window", required=True,
        )

    arrival = evidence.get("late_arrival_users")
    if arrival and (arrival.missing_users or arrival.unverified_users):
        parts = []
        if arrival.missing_users:
            parts.append(f"截点前未收到 {arrival.missing_users} 人的有效事件")
        if arrival.unverified_users:
            parts.append(f"有 {arrival.unverified_users} 人的采集批次待核对")
        add("late_arrival", "，".join(parts) + "。", "late_arrival_users", required=True)
    elif report.finding == "late_arrival":
        add("late_arrival_pending", "截点前后人数有差异，需核对晚到事件与采集批次。", "layer_counts", required=True)

    cleaning = evidence.get("cleaning_user_diff")
    if cleaning and (cleaning.missing_users or cleaning.extra_users):
        parts = []
        if cleaning.missing_users:
            parts.append(f"清洗少计 {cleaning.missing_users} 人")
        if cleaning.extra_users:
            parts.append(f"清洗多计 {cleaning.extra_users} 人")
        sources = cleaning.missing_by_source or []
        if sources:
            parts.append("缺失来源包括" + "、".join(f"{item.source} {item.missing_users} 人" for item in sources))
        add("cleaning_difference", "，".join(parts) + "。", "cleaning_user_diff", required=True)

        lineage = evidence.get("report_lineage")
        rule = lineage.rule_snapshot if lineage else None
        replay = evidence.get("replay_cleaning_rule")
        if report.finding == "cleaning_rule_misfilter" and rule and rule.version and replay and replay.matches_clean_users:
            add(
                "cleaning_rule_confirmed", f"当次清洗规则 {rule.version} 过滤了缺失来源，复算名单与实际一致，确认由该规则造成漏数。",
                "report_lineage", "cleaning_user_diff", "replay_cleaning_rule", required=True,
            )
        else:
            reason = "缺少当次清洗规则快照，" if lineage and rule is None else ""
            add(
                "cleaning_cause_pending", f"{reason}清洗差异的具体原因待确认。",
                "report_lineage", "cleaning_user_diff", "replay_cleaning_rule", required=True,
            )
    elif report.finding in {"transform_loss", "multiple_gaps"} and layers and layers.raw_at_cutoff != layers.clean:
        add(
            "cleaning_cause_pending", "截点前原始人数和清洗人数有差异，需核对用户明细与当次清洗规则。",
            "layer_counts", "report_lineage", required=True,
        )

    if not facts:
        raise ValueError("缺少可用于解释的诊断事实")
    return facts


def select_facts(answer: Any, available: dict[str, ReportFact]) -> list[dict[str, Any]]:
    chosen = FactSelection.model_validate(answer).fact_ids
    if len(set(chosen)) != len(chosen) or any(fact_id not in available for fact_id in chosen):
        raise ValueError("模型选择的事实编号无效")
    ordered = chosen + [fact_id for fact_id, fact in available.items() if fact.required and fact_id not in chosen]
    return [
        {"id": fact_id, "text": available[fact_id].text, "evidence_ids": list(available[fact_id].evidence_ids)}
        for fact_id in ordered
    ]
