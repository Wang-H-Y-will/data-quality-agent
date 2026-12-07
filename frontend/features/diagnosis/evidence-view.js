import { element } from "../../shared/dom.js";
import { formatUtc } from "../../shared/diagnosis-format.js";

const panel = document.getElementById("evidence");
const navigation = document.getElementById("evidence-navigation");
const lineage = document.getElementById("lineage");
const lineageStages = document.getElementById("lineage-stages");
const lineageMeta = document.getElementById("lineage-meta");
const list = document.getElementById("evidence-items");

const titles = {
    report_window: "日报与历史基线",
    report_reconciliation: "当天日报对账",
    layer_counts: "四层人数取数明细",
    source_counts: "按来源拆分",
    report_lineage: "批次、规则与指标口径",
    late_arrival_users: "晚到用户来源",
    cleaning_user_diff: "清洗用户差集",
    replay_cleaning_rule: "规则复算结果",
};

const columnNames = {
    day: "统计日", dau: "日报人数", cutoff: "日报截点", metric_scope: "业务口径",
    raw_all: "原始层全部", raw_at_cutoff: "截止前原始层", clean: "清洗后", report: "已发布日报",
    source: "来源", layer: "环节", recorded_publish_id: "日报记录的发布批次",
    publish_run_id: "发布批次", clean_run_id: "清洗批次", ingest_run_id: "原始输入批次",
    rule_snapshot: "实际规则", clean_output_rows: "清洗批次产出行数", ingest_output_rows: "采集批次产出行数",
    ingest_rows: "采集明细行数", expected_dau: "应有用户", clean_dau: "清洗用户", clean_rows: "清洗明细行数",
    missing_users: "少计", extra_users: "多计",
    missing_sources: "缺失来源", missing_by_source: "分来源少计人数",
    unverified_users: "尚待核对批次的用户",
    replay_dau: "复算人数", matches_clean_users: "复算名单与清洗一致",
    clean_batch_rows: "清洗批次明细行数", report_dau: "日报人数",
    report_minus_clean: "日报减清洗复算", status: "对账结果", reason: "待核对事项",
    trigger_reasons: "触发详细排查的原因",
};

const reconciliationLabels = { matched: "一致", mismatch: "有差异", unavailable: "证据不足" };
const triggerLabels = {
    historical_drop: "历史降幅异常",
    historical_drop_near_threshold: "降幅接近 20% 告警阈值",
    scope_changed: "指标口径变化",
    report_mismatch: "当天对账有差异",
};

function cellText(value, column) {
    if (value === null || value === undefined) return "—";
    if (column === "status") return reconciliationLabels[value] || String(value);
    if (column === "trigger_reasons") return value.map(reason => triggerLabels[reason] || reason).join("、") || "无";
    if (typeof value === "boolean") return value ? "是" : "否";
    if (Array.isArray(value) && value.every(item => typeof item === "string")) return value.join("、") || "无";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
}

function renderRows(rows) {
    if (rows.length === 0) return element("p", "meta", "查询未返回记录。");
    const columns = [...new Set(rows.flatMap(row => Object.keys(row)))];
    const wrapper = element("div", "evidence-table-wrap");
    const table = element("table", "data-table evidence-table");
    const headers = table.createTHead().insertRow();
    for (const key of columns) {
        headers.append(element("th", "", columnNames[key] || key));
    }
    const body = table.createTBody();
    for (const row of rows) {
        const tr = body.insertRow();
        for (const key of columns) tr.append(element("td", "", cellText(row[key], key)));
    }
    wrapper.append(table);
    return wrapper;
}

function renderEvidence(item) {
    const detail = element("details", "evidence-detail");
    detail.dataset.evidenceId = item.id;
    detail.id = "evidence-" + item.id;
    const content = element("div", "evidence-content");
    const rows = element("div");
    rows.append(element("h4", "", "汇总证据"), renderRows(item.rows));
    content.append(rows);
    detail.append(element("summary", "", titles[item.id] || item.id), content);
    return detail;
}

export function renderEvidencePanel(items = []) {
    const record = items.find(item => item.id === "report_lineage")?.rows[0];
    panel.hidden = !items.length;
    navigation.hidden = panel.hidden;
    lineage.hidden = !record;
    if (record) {
        const batches = [
            ["发布批次", record.publish_run_id],
            ["清洗批次", record.clean_run_id],
            ["采集批次", record.ingest_run_id],
        ];
        lineageStages.replaceChildren(...batches.map(([name, id]) => {
            const stage = element("li");
            stage.append(element("span", "step-label", name), element("strong", "step-value", id == null ? "待核对" : "#" + id));
            return stage;
        }));
        const rule = record.rule_snapshot?.version || "待核对";
        lineageMeta.textContent = "日报截点 " + formatUtc(record.cutoff) + "  ·  实际规则 " + rule;
    }
    list.replaceChildren(...items.map(renderEvidence));
}

export function evidenceButton(id) {
    const detail = document.getElementById("evidence-" + id);
    const title = detail?.querySelector("summary");
    if (!title) return null;
    const button = element("button", "", title.textContent);
    button.type = "button";
    button.addEventListener("click", () => {
        detail.open = true;
        title.focus({ preventScroll: true });
        title.scrollIntoView({ block: "center" });
    });
    return button;
}
