"""Build answers from the verified evidence in the selected report."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from packages.agent.followup.contracts import Source, Stage, Topic
from packages.ai.model_input import ModelReport
from packages.ai.report_facts import ReportFact, report_facts


@dataclass(frozen=True)
class Answer:
    text: str
    evidence: tuple[str, ...] = ()
    insufficient: bool = False


FINDINGS = {
    "no_anomaly": "本次诊断未触发详细排查。",
    "missing_report": "当前报告记录了当天日报缺失，应核对发布任务。",
    "insufficient_history": "报告缺少可比的七天基线，无法判断历史降幅。",
    "reconciliation_unavailable": "已取得当日日报，清洗层对账仍待确认。",
    "late_arrival": "已发现采集晚到相关差异。",
    "transform_loss": "已发现清洗环节漏计或多计。",
    "cleaning_membership_mismatch": "已确认清洗后的用户集合有差异，即使总人数可以相同。",
    "cleaning_rule_misfilter": "已确认当次清洗规则使日报少计。",
    "report_mismatch": "已发布日报和按日报口径核对的清洗人数不一致。",
    "multiple_gaps": "本次在多个环节发现差异，需要分别核对。",
    "raw_activity_drop": "下降在原始层已可见，具体属于真实活跃下降还是上报遗漏仍需独立证据。",
    "metric_scope_changed": "当天统计口径与历史不同，降幅需要按相同口径重算。",
}
INSUFFICIENT = Answer("当前报告没有足够证据回答这项问题。", insufficient=True)
SOURCE_LABELS = {"web": "Web", "mobile": "Mobile"}

Row = dict[str, Any]
Facts = dict[str, ReportFact]


def _cite(facts: Facts, *names: str) -> Answer | None:
    chosen = [facts[name] for name in names if name in facts]
    if not chosen:
        return None
    return Answer(
        "".join(item.text for item in chosen),
        tuple(dict.fromkeys(identifier for item in chosen for identifier in item.evidence_ids)),
    )


def _pending(answer: Answer | None) -> Answer:
    return Answer(answer.text, answer.evidence, insufficient=True) if answer else INSUFFICIENT


def _sources(rows: dict[str, Row], stage: Stage | None, source: Source | None) -> Answer:
    labels = {"cleaning_user_diff": "清洗", "late_arrival_users": "采集晚到"}
    keys = {
        "cleaning": ("cleaning_user_diff",),
        "arrival": ("late_arrival_users",),
        "publication": (),
        None: ("cleaning_user_diff", "late_arrival_users"),
    }[stage]
    by_source = []
    evidence = []
    recorded = False
    multiple_sources = False
    for key in keys:
        row = rows.get(key)
        if row is None:
            continue
        evidence.append(key)
        groups = row.get("missing_by_source") or []
        recorded |= bool(groups)
        picked = [group for group in groups if source is None or group["source"].casefold() == source]
        if picked:
            multiple_sources |= len(picked) > 1
            counts = "、".join(
                f"{SOURCE_LABELS.get(group['source'].casefold(), '其他来源')} {group['missing_users']} 人"
                for group in picked
            )
            total = ""
            if source is None:
                total = f"确认少计 {row['missing_users']} 人。" if key == "cleaning_user_diff" else f"确认晚到 {row['missing_users']} 人。"
            by_source.append(f"{labels[key]}{total}已核实的缺失来源为 {counts}。")
    if by_source:
        note = "同一用户可出现在多个来源，各来源人数按端统计。" if multiple_sources else ""
        return Answer("".join(by_source) + note, tuple(evidence))
    if source and recorded:
        return Answer(f"在当前报告已核实的来源拆分中，未记录 {SOURCE_LABELS[source]} 的缺失。", tuple(evidence))
    return Answer("当前报告没有可核对的缺失来源明细。", tuple(evidence), insufficient=True)


def _reconciliation(facts: Facts, rows: dict[str, Row]) -> Answer:
    difference = _cite(facts, "publication_difference")
    if difference:
        return difference
    row = rows.get("report_reconciliation")
    if row and row["status"] == "matched":
        return Answer(f"已发布日报为 {row['report_dau']} 人，清洗层按日报口径核对为 {row['clean_dau']} 人，两边人数一致。",
                      ("report_reconciliation",))
    return _pending(_cite(facts, "reconciliation_unavailable"))


def _membership(rows: dict[str, Row]) -> Answer:
    diff = rows.get("cleaning_user_diff")
    if not diff:
        return INSUFFICIENT
    parts = []
    ids = ["cleaning_user_diff"]
    missing, extra = diff["missing_users"], diff["extra_users"]
    if missing or extra:
        parts.append(f"按当日口径应有 {diff['expected_dau']} 人，清洗名单为 {diff['clean_dau']} 人。"
                     f"名单少了 {missing} 人，多了 {extra} 人。")
        if missing == extra and diff["expected_dau"] == diff["clean_dau"]:
            parts.append("少计和多计相互抵消，所以总人数相同。")
    else:
        parts.append("按当日口径逐人比对，清洗名单的少计和多计均为 0 人。")
    replay = rows.get("replay_cleaning_rule")
    if replay:
        ids.append("replay_cleaning_rule")
        match = "一致" if replay["matches_clean_users"] else "不一致"
        parts.append(f"按当次清洗规则复算为 {replay['replay_dau']} 人，复算名单与实际清洗名单{match}。")
    return Answer("".join(parts), tuple(ids))


def _rule(facts: Facts, rows: dict[str, Row]) -> Answer:
    checked = _cite(facts, "cleaning_rule_confirmed")
    lineage = rows.get("report_lineage") or {}
    replay = rows.get("replay_cleaning_rule")
    if checked:
        rule = lineage.get("rule_snapshot") or {}
        excluded = "、".join(SOURCE_LABELS.get(source.casefold(), "其他已配置来源")
                            for source in (rule.get("excluded_sources") or []))
        note = f"当次规则排除 {excluded}。" if excluded else ""
        if replay:
            note += f"复算人数为 {replay['replay_dau']} 人。"
        return Answer(checked.text + note, checked.evidence)
    if replay and replay.get("matches_clean_users") is False:
        return Answer(f"按当次规则复算为 {replay['replay_dau']} 人。逐人比较后名单不一致，规则是否造成差异仍待确认。",
                      ("replay_cleaning_rule",), insufficient=True)
    pending = _cite(facts, "cleaning_cause_pending", "reconciliation_unavailable")
    if pending:
        return _pending(pending)
    if not lineage or not lineage.get("rule_snapshot"):
        return Answer("当前报告缺少可核对的实际清洗规则，原因待确认。",
                      ("report_lineage",) if lineage else (), insufficient=True)
    rule = lineage["rule_snapshot"]
    excluded = "、".join(SOURCE_LABELS.get(item.casefold(), "其他已配置来源")
                        for item in (rule.get("excluded_sources") or []))
    statement = f"当次清洗规则排除 {excluded}。" if excluded else "当次规则没有记录排除来源。"
    if replay and replay.get("matches_clean_users") is True:
        return Answer(
            f"{statement}规则复算为 {replay['replay_dau']} 人，复算名单与实际名单一致。"
            "当前报告的业务结论可结合当天的统计口径核对。",
            ("report_lineage", "replay_cleaning_rule"),
        )
    return Answer(statement + "当前报告没有足够证据确认该规则造成漏数。",
                  ("report_lineage",), insufficient=True)


def _arrival(facts: Facts, rows: dict[str, Row]) -> Answer:
    statement = _cite(facts, "late_arrival")
    if statement:
        return statement
    arrival = rows.get("late_arrival_users")
    if arrival and arrival.get("missing_users") == 0 and arrival.get("unverified_users") == 0:
        return Answer("本次查到的采集证据中，已确认的晚到人数为 0。", ("late_arrival_users",))
    return _pending(_cite(facts, "late_arrival_pending"))


def _lineage(rows: dict[str, Row]) -> Answer:
    lineage = rows.get("report_lineage")
    if not lineage:
        return INSUFFICIENT
    items = [
        ("发布", lineage.get("publish_run_id")),
        ("清洗", lineage.get("clean_run_id")),
        ("采集", lineage.get("ingest_run_id")),
    ]
    summary = "、".join(f"{label}批次 #{number}" if number is not None else f"{label}批次待核对"
                       for label, number in items)
    return Answer(f"这份日报的批次关系为 {summary}。", ("report_lineage",),
                  insufficient=any(number is None for _, number in items))


def _metric_scope(rows: dict[str, Row]) -> Answer:
    scope = (rows.get("report_lineage") or {}).get("metric_scope")
    if not scope:
        return Answer("当前报告缺少可核对的当天统计口径。", ("report_lineage",) if rows.get("report_lineage") else (),
                      insufficient=True)
    names = {"login": "登录", "task_created": "创建任务", "commented": "评论"}
    kinds = "、".join(names.get(item, "其他已配置事件") for item in (scope.get("event_kinds") or []))
    sources = "、".join(SOURCE_LABELS.get(item.casefold(), "其他已配置来源") for item in (scope.get("sources") or []))
    if not kinds or not sources:
        return Answer("报告的统计口径缺少事件类型或来源。", ("report_lineage",), insufficient=True)
    return Answer(f"当天按有效事件去重统计活跃用户。事件包括 {kinds}，纳入来源为 {sources}。", ("report_lineage",))


def _cutoff(rows: dict[str, Row]) -> Answer:
    lineage = rows.get("report_lineage")
    cutoff = (lineage or {}).get("cutoff")
    if not cutoff:
        return INSUFFICIENT
    try:
        time = datetime.fromisoformat(cutoff)
    except (TypeError, ValueError):
        return INSUFFICIENT
    if time.tzinfo is None:
        return INSUFFICIENT
    utc = time.astimezone(timezone.utc)
    local = time.astimezone(timezone(timedelta(hours=8)))
    scope = lineage.get("metric_scope")
    if scope is None:
        inclusive = "报告未记录恰好在截点的事件如何计入。"
    elif scope.get("cutoff_inclusive", True) is False:
        inclusive = "与截点恰好相等的入库事件归入后续批次。"
    else:
        inclusive = "与截点恰好相等的入库事件计入。"
    return Answer(f"这份日报的取数截点是 {utc:%Y-%m-%d %H:%M} UTC，即北京时间 {local:%Y-%m-%d %H:%M}。{inclusive}",
                  ("report_lineage",))


def _evidence_gap(facts: Facts) -> Answer:
    pending = _cite(facts, "reconciliation_unavailable", "cleaning_cause_pending",
                    "late_arrival_pending", "baseline_unavailable", "raw_activity_drop")
    if pending:
        return _pending(pending)
    return _cite(facts, "cleaning_rule_confirmed", "publication_difference", "missing_report") or Answer(
        "当前报告没有标记具体的证据缺口。可从诊断证据查看这次核对的范围。",
        ("report_window",),
    )


def answer_question(report: Row, topic: Topic, stage: Stage | None, source: Source | None) -> Answer:
    try:
        verified = ModelReport.model_validate(report)
        facts = report_facts(verified)
    except ValueError:
        return INSUFFICIENT

    rows = {item["id"]: item["rows"][0] for item in report["evidence"] if item["rows"]}
    match topic:
        case Topic.OVERVIEW:
            context = _cite(
                facts, "historical_change", "historical_drop_near_threshold", "scope_changed",
                "publication_difference", "reconciliation_unavailable", "late_arrival", "cleaning_difference",
            )
            label = FINDINGS.get(verified.finding)
            return Answer(label + (context.text if context else ""), context.evidence if context else ("report_window",),
                          bool(verified.finding in {"insufficient_history", "reconciliation_unavailable"})) if label else INSUFFICIENT
        case Topic.BASELINE:
            summary = _cite(facts, "published_dau", "historical_change", "scope_changed", "baseline_unavailable")
            return summary or _pending(_cite(facts, "missing_report"))
        case Topic.DAILY_HISTORY:
            window = next((item for item in verified.evidence if item.id == "report_window"), None)
            if window is None:
                return INSUFFICIENT
            history = [row for row in window.rows if row.day and row.day < verified.day and row.dau is not None]
            if not history:
                return Answer("当前报告缺少历史日报人数。", ("report_window",), insufficient=True)
            values = "、".join(f"{row.day:%m-%d} {row.dau} 人" for row in history)
            note = "，历史记录不足七天" if len(history) < 7 else ""
            return Answer(f"当前报告保存的历史日报为 {values}{note}。", ("report_window",), len(history) < 7)
        case Topic.LAYERS:
            return _cite(facts, "layer_counts") or _pending(_cite(facts, "reconciliation_unavailable"))
        case Topic.RECONCILIATION:
            return _reconciliation(facts, rows)
        case Topic.SOURCES:
            return _sources(rows, stage, source)
        case Topic.MEMBERSHIP:
            return _membership(rows)
        case Topic.CLEANING:
            return _cite(facts, "cleaning_difference", "cleaning_cause_pending") or _membership(rows)
        case Topic.ARRIVAL:
            return _arrival(facts, rows)
        case Topic.RULE:
            return _rule(facts, rows)
        case Topic.LINEAGE:
            return _lineage(rows)
        case Topic.METRIC_SCOPE:
            return _metric_scope(rows)
        case Topic.CUTOFF:
            return _cutoff(rows)
        case Topic.EVIDENCE_GAP:
            return _evidence_gap(facts)

