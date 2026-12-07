"""LangGraph workflow for an alert-day DAU diagnosis."""

from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from packages.agent.cleaning_diagnosis import report_scope_changed, verify_cleaning
from packages.agent.evidence_client import EvidenceChanged, EvidenceSource
from packages.evidence_service.contracts import DetailsRequest, Evidence, HISTORY_DAYS, PrecheckRequest, PrecheckResponse

ALERT_DROP_PERCENT = 20
NEAR_ALERT_DROP_PERCENT = 18
FINDINGS = {
    "no_anomaly": "日报降幅未达到告警阈值，当天对账一致。",
    "missing_report": "当天没有日报记录，优先检查报表发布任务。",
    "insufficient_history": "此前七天的日报不完整，或基线为零，无法计算可比降幅。",
    "reconciliation_unavailable": "日报降幅未达到告警阈值，且当天对账证据不足。",
    "late_arrival": "发现截止后收到的事件，可结合入库批次核对受影响用户。",
    "transform_loss": "截止前的原始活跃人数与清洗层不一致，先核对清洗规则。",
    "report_mismatch": "日报人数与清洗层重算人数不一致，检查汇总口径和发布逻辑。",
    "multiple_gaps": "多个环节同时出现差异，需要分别核对每个环节。",
    "raw_activity_drop": "当前各层人数一致，下降在原始层已可见。还需独立证据区分真实活跃下降与上报丢失。",
}


class DiagnosisState(TypedDict, total=False):
    day: str
    cutoff: str
    evidence: list[Evidence]
    cleaning_evidence: list[Evidence]
    baseline_dau: float | None
    report_dau: int
    drop_percent: float | None
    scope_changed: bool
    trigger_reasons: list[str]
    finding: str
    summary: str


def build_workflow(source: EvidenceSource, initial: PrecheckResponse):
    def check_report(state: DiagnosisState) -> DiagnosisState:
        day = initial.day
        evidence = initial.evidence[0].model_dump()
        rows = evidence["rows"]
        if not rows or rows[-1]["day"] != day.isoformat():
            return {"finding": "missing_report", "evidence": [evidence]}
        current = rows[-1]
        result: DiagnosisState = {
            "cutoff": current["cutoff"], "report_dau": current["dau"],
            "baseline_dau": None, "drop_percent": None, "scope_changed": False,
            "trigger_reasons": [], "evidence": [evidence],
        }
        historical_dau = sum(row["dau"] for row in rows[:-1])
        if len(rows) != HISTORY_DAYS + 1 or not historical_dau:
            return result
        baseline = historical_dau / HISTORY_DAYS
        scaled_drop = 100 * (historical_dau - HISTORY_DAYS * current["dau"])
        drop = scaled_drop / historical_dau
        if report_scope_changed(rows):
            result["scope_changed"] = True
            result["trigger_reasons"] = ["scope_changed"]
        else:
            result.update(baseline_dau=baseline, drop_percent=round(drop, 2))
            if scaled_drop >= ALERT_DROP_PERCENT * historical_dau:
                result["trigger_reasons"] = ["historical_drop"]
            elif scaled_drop >= NEAR_ALERT_DROP_PERCENT * historical_dau:
                result["trigger_reasons"] = ["historical_drop_near_threshold"]
        return result

    def check_reconciliation(state: DiagnosisState) -> DiagnosisState:
        lineage, reconciliation = [item.model_dump() for item in initial.evidence[1:]]
        check = reconciliation["rows"][0]
        reasons = list(state["trigger_reasons"])
        if check["status"] == "mismatch":
            reasons.append("report_mismatch")
        check["trigger_reasons"] = reasons
        result: DiagnosisState = {
            "trigger_reasons": reasons,
            "evidence": [*state["evidence"], lineage, reconciliation],
        }
        if not reasons:
            if state["baseline_dau"] is None:
                result["finding"] = "insufficient_history"
            elif check["status"] == "unavailable":
                result["finding"] = "reconciliation_unavailable"
            else:
                result["finding"] = "no_anomaly"
        return result

    def compare_layers(state: DiagnosisState) -> DiagnosisState:
        response = source.details(DetailsRequest(
            day=initial.day, publish_run_id=initial.publish_run_id, version=initial.version,
        ))
        details = {item.id: item.model_dump() for item in response.evidence}
        counts = details["layer_counts"]["rows"][0]
        layer_evidence = [details["layer_counts"], details["source_counts"]]

        late_gap = counts["raw_all"] > counts["raw_at_cutoff"]
        if arrivals := details.get("late_arrival_users"):
            layer_evidence.append(arrivals)
            late = arrivals["rows"][0]
            late_gap = late["missing_users"] > 0 or late["unverified_users"] > 0

        gaps = [
            (late_gap, "late_arrival"),
            (counts["raw_at_cutoff"] != counts["clean"], "transform_loss"),
            ("report_mismatch" in state["trigger_reasons"], "report_mismatch"),
        ]
        findings = [finding for present, finding in gaps if present]
        if len(findings) > 1:
            finding = "multiple_gaps"
        elif findings:
            finding = findings[0]
        else:
            finding = "raw_activity_drop"
        return {
            "finding": finding,
            "evidence": [*state["evidence"], *layer_evidence],
            "cleaning_evidence": [
                details[name] for name in ("cleaning_user_diff", "replay_cleaning_rule") if name in details
            ],
        }

    def check_cleaning(state: DiagnosisState) -> DiagnosisState:
        lineage = next(item["rows"][0] for item in state["evidence"] if item["id"] == "report_lineage")
        finding, summary, evidence = verify_cleaning(
            lineage, state["cleaning_evidence"], scope_changed=state["scope_changed"],
        )
        previous = state["finding"]
        if (
            summary and previous != "transform_loss"
            and not (previous == "raw_activity_drop" and state["scope_changed"])
        ):
            summary = f"{FINDINGS[previous]} {summary}"
        if previous == "multiple_gaps" or (
            previous in {"late_arrival", "report_mismatch"}
            and finding in {"cleaning_membership_mismatch", "transform_loss", "cleaning_rule_misfilter"}
        ):
            finding = "multiple_gaps"
        return {"finding": finding or previous, "summary": summary, "evidence": [*state["evidence"], *evidence]}

    def summarize(state: DiagnosisState) -> DiagnosisState:
        summary = state.get("summary") or FINDINGS[state["finding"]]
        reasons = state.get("trigger_reasons", [])
        if "historical_drop" in reasons:
            summary += f"日报较前七天均值下降 {state['drop_percent']:g}%。"
        elif "historical_drop_near_threshold" in reasons:
            summary += f"日报较前七天均值下降 {state['drop_percent']:g}%，接近 {ALERT_DROP_PERCENT}% 告警阈值。"
        if "scope_changed" in reasons:
            summary += "与历史日报统计口径不同，降幅待按同口径重算。"
        elif reasons and state["baseline_dau"] is None:
            summary += FINDINGS["insufficient_history"]
        check = next((item["rows"][0] for item in state["evidence"] if item["id"] == "report_reconciliation"), None)
        if check and check["status"] == "mismatch":
            difference = check["report_minus_clean"]
            direction = "多" if difference > 0 else "少"
            summary += f"当天对账发现日报 {check['report_dau']} 人，按口径从清洗明细复算 {check['clean_dau']} 人，日报{direction} {abs(difference)} 人。"
        elif check and check["status"] == "unavailable":
            summary += f"{check['reason']}，当天对账待确认。"
        return {"summary": summary}

    graph = StateGraph(DiagnosisState)
    graph.add_node("check_report", check_report)
    graph.add_node("check_reconciliation", check_reconciliation)
    graph.add_node("compare_layers", compare_layers)
    graph.add_node("check_cleaning", check_cleaning)
    graph.add_node("summarize", summarize)
    graph.add_edge(START, "check_report")
    graph.add_conditional_edges(
        "check_report",
        lambda state: "summarize" if "finding" in state else "check_reconciliation",
        ["summarize", "check_reconciliation"],
    )
    graph.add_conditional_edges(
        "check_reconciliation",
        lambda state: "summarize" if "finding" in state else "compare_layers",
        ["summarize", "compare_layers"],
    )
    graph.add_edge("compare_layers", "check_cleaning")
    graph.add_edge("check_cleaning", "summarize")
    graph.add_edge("summarize", END)
    return graph.compile()


def diagnose(
    source: EvidenceSource, day: str, *, initial: PrecheckResponse | None = None,
) -> dict[str, Any]:
    request = PrecheckRequest(day=date.fromisoformat(day))
    precheck = initial or source.precheck(request)
    try:
        report = build_workflow(source, precheck).invoke({"day": day})
    except EvidenceChanged:
        if initial is not None:
            raise
        precheck = source.precheck(request)
        report = build_workflow(source, precheck).invoke({"day": day})
    report.pop("cleaning_evidence", None)
    return report
