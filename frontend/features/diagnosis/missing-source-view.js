import { element } from "../../shared/dom.js";
import { formatNumber } from "../../shared/diagnosis-format.js";

const panel = document.getElementById("missing-sources");
const list = document.getElementById("missing-source-stages");
const overlap = document.getElementById("missing-source-overlap");
const sourceLabels = new Map([["web", "Web"], ["mobile", "Mobile"]]);

function sourceLabel(source) {
    return sourceLabels.get(source) || source;
}

function stageCard(title, description, evidenceId, breakdown = []) {
    const card = element("li", "missing-source-stage");
    card.append(element("h4", "", title), element("p", "", description));
    if (breakdown.length) {
        const sources = element("ul", "missing-source-breakdown");
        for (const { source, missing_users: count } of breakdown) {
            sources.append(element("li", "", sourceLabel(source) + " " + formatNumber(count) + " 人"));
        }
        card.append(sources);
    }
    const evidence = document.getElementById("evidence-" + evidenceId);
    if (evidence) {
        const button = element("button", "missing-source-evidence", "查看取证");
        button.type = "button";
        button.setAttribute("aria-label", "查看" + title + "取证");
        button.addEventListener("click", () => {
            evidence.open = true;
            const summary = evidence.querySelector("summary");
            summary.focus({ preventScroll: true });
            summary.scrollIntoView({ block: "center" });
        });
        card.append(button);
    }
    return card;
}

export function renderMissingSources(run, items) {
    const evidence = new Map(items.map(item => [item.id, item.rows[0]]));
    const counts = evidence.get("layer_counts");
    const late = evidence.get("late_arrival_users");
    const cleaning = evidence.get("cleaning_user_diff");
    const cards = [];

    const lateGapWithoutSourceEvidence = !late && counts && counts.raw_all > counts.raw_at_cutoff;
    if (late?.missing_users || late?.unverified_users || lateGapWithoutSourceEvidence) {
        let description = "来源待确认，报告未记录可核对的晚到来源。";
        if (late) {
            const messages = [];
            if (late.missing_users) messages.push("截点前未收到 " + formatNumber(late.missing_users) + " 人的有效事件");
            if (late.unverified_users) messages.push(formatNumber(late.unverified_users) + " 人的采集批次待核对");
            description = messages.join("，") + "。";
        }
        cards.push(stageCard("采集晚到", description, late ? "late_arrival_users" : "layer_counts", late?.missing_by_source));
    }

    if (cleaning) {
        let description = "清洗少计 " + formatNumber(cleaning.missing_users) + " 人";
        if (cleaning.extra_users) description += "、多计 " + formatNumber(cleaning.extra_users) + " 人";
        if (!cleaning.missing_by_source && cleaning.missing_sources?.length) {
            description += "，涉及 " + cleaning.missing_sources.map(sourceLabel).join("、") + "，分来源人数未记录";
        }
        cards.push(stageCard("清洗处理", description + "。", "cleaning_user_diff", cleaning.missing_by_source));
    } else if (counts && counts.raw_at_cutoff !== counts.clean) {
        cards.push(stageCard("清洗处理", "来源待确认，缺少可核对的当次批次或统计口径。", "report_lineage"));
    }

    const reconciliation = evidence.get("report_reconciliation");
    const reportDifference = reconciliation ? reconciliation.report_minus_clean : counts && counts.report - counts.clean;
    if (reportDifference) {
        const description = (reportDifference > 0 ? "日报比清洗复算多 " : "日报比清洗复算少 ")
            + formatNumber(Math.abs(reportDifference)) + " 人，来源待确认。";
        cards.push(stageCard("日报汇总与发布", description, reconciliation ? "report_reconciliation" : "layer_counts"));
    }
    if (run.finding === "raw_activity_drop") {
        cards.push(stageCard("原始层下降", "可查看各端的活跃人数，缺失用户来源需独立上报证据确认。", "source_counts"));
    }

    list.replaceChildren(...cards);
    panel.hidden = cards.length === 0;
    const hasMultipleSources = late?.missing_by_source?.length > 1 || cleaning?.missing_by_source?.length > 1;
    overlap.hidden = !hasMultipleSources;
}
