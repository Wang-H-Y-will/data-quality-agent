const findings = {
    no_anomaly: { label: "未达到下降告警", tone: "ok" },
    missing_report: { label: "当日缺报", tone: "alert" },
    insufficient_history: { label: "历史基线不足", tone: "neutral" },
    reconciliation_unavailable: { label: "日报对账证据不足", tone: "neutral" },
    late_arrival: { label: "数据晚到", tone: "alert" },
    transform_loss: { label: "清洗人数差异", tone: "alert" },
    report_mismatch: { label: "日报汇总差异", tone: "alert" },
    multiple_gaps: { label: "多个环节存在差异", tone: "alert" },
    raw_activity_drop: { label: "原始层人数下降", tone: "alert" },
    cleaning_rule_misfilter: { label: "确认清洗规则误过滤", tone: "alert" },
    cleaning_membership_mismatch: { label: "清洗名单差异", tone: "alert" },
    metric_scope_changed: { label: "统计口径变化", tone: "neutral" },
};

const numbers = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });

export function describeDiagnosis(run) {
    if (run.status === "failed") return { label: "诊断执行失败", tone: "error" };
    if (run.status === "running") return { label: "诊断进行中", tone: "neutral" };
    return findings[run.finding] || { label: "诊断已完成", tone: "neutral" };
}

export function formatNumber(value) {
    return Number.isFinite(value) ? numbers.format(value) : "—";
}

export function formatChange(dropPercent) {
    if (!Number.isFinite(dropPercent)) return "—";
    const sign = dropPercent > 0 ? "−" : dropPercent < 0 ? "+" : "";
    return sign + formatNumber(Math.abs(dropPercent)) + "%";
}

export function formatUtc(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toISOString().slice(0, 19).replace("T", " ") + " UTC";
}
