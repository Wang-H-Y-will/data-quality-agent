import { element, showNotice } from "../../shared/dom.js";
import { describeDiagnosis, formatChange, formatNumber } from "../../shared/diagnosis-format.js";
import { evidenceButton, renderEvidencePanel } from "./evidence-view.js";
import { renderFollowup } from "./followup-view.js";
import { renderMissingSources } from "./missing-source-view.js";

const notice = document.getElementById("diagnosis-notice");
const empty = document.getElementById("diagnosis-empty");
const content = document.getElementById("diagnosis-content");
const meta = document.getElementById("diagnosis-meta");
const badge = document.getElementById("diagnosis-badge");
const finding = document.getElementById("finding-box");
const title = document.getElementById("finding-title");
const summary = document.getElementById("finding-summary");
const metrics = document.getElementById("diagnosis-metrics");
const baseline = document.getElementById("baseline-dau");
const report = document.getElementById("report-dau");
const change = document.getElementById("dau-change");
const modelPanel = document.getElementById("model-explanation");
const modelMeta = document.getElementById("model-explanation-meta");
const modelText = document.getElementById("model-explanation-text");
const modelFacts = document.getElementById("model-explanation-facts");
const layerPanel = document.getElementById("layers");
const layerSteps = document.getElementById("layer-stages");

function renderLayers(items) {
    const counts = items.find(item => item.id === "layer_counts")?.rows[0];
    layerPanel.hidden = !counts;
    if (!counts) return;

    const steps = [
        ["原始层全部", counts.raw_all],
        ["截止前原始层", counts.raw_at_cutoff],
        ["清洗后", counts.clean],
        ["已发布日报", counts.report],
    ];
    const largest = Math.max(0, ...steps.map(([, count]) => Number.isFinite(count) ? count : 0));
    layerSteps.replaceChildren(...steps.map(([label, count], index) => {
        const step = element("li");
        if (index > 0 && count !== steps[index - 1][1]) step.dataset.gap = "true";
        const bar = element("span", "step-bar");
        bar.setAttribute("aria-hidden", "true");
        const progress = largest > 0 && Number.isFinite(count) ? 100 * count / largest : 0;
        bar.style.setProperty("--step-progress", progress + "%");
        step.append(element("span", "step-label", label), element("strong", "step-value", formatNumber(count)), bar);
        return step;
    }));
}

function renderModelFact(fact) {
    const row = element("li");
    const evidence = element("div", "model-explanation-evidence");
    for (const id of fact.evidence_ids) {
        const button = evidenceButton(id);
        if (button) evidence.append(button);
    }
    row.append(element("p", "", fact.text), evidence);
    return row;
}

function renderModelExplanation(explanation) {
    modelFacts.replaceChildren();
    modelPanel.hidden = !explanation;
    if (!explanation) return;

    modelMeta.textContent = explanation.model || "";
    modelMeta.hidden = !modelMeta.textContent;
    const facts = explanation.facts || [];
    modelText.hidden = facts.length > 0;
    if (!facts.length) {
        modelText.textContent = (explanation.error || "暂时无法生成通过校验的模型解释。") + "规则诊断和证据已保存。";
        return;
    }
    modelFacts.replaceChildren(...facts.map(renderModelFact));
}

export function showDiagnosisNotice(message = "", tone = "info") {
    showNotice(notice, message, tone);
    empty.hidden = Boolean(message);
    content.hidden = true;
    meta.hidden = true;
    badge.hidden = true;
    renderEvidencePanel();
    renderFollowup();
}

export function renderDiagnosis(run) {
    const descriptor = describeDiagnosis(run);
    const items = run.evidence || [];
    const numbers = [run.baseline_dau, run.report_dau, run.drop_percent];
    showNotice(notice);
    empty.hidden = true;
    content.hidden = false;
    meta.hidden = false;
    meta.textContent = run.day + " UTC  ·  诊断 #" + run.run_id;
    badge.hidden = false;
    badge.textContent = { completed: "已完成", running: "执行中", failed: "失败" }[run.status] || run.status;
    badge.dataset.tone = descriptor.tone;
    finding.dataset.tone = descriptor.tone;
    title.textContent = descriptor.label;
    summary.textContent = run.summary || run.error_detail || "";
    summary.hidden = !summary.textContent;

    metrics.hidden = !numbers.some(Number.isFinite);
    baseline.textContent = formatNumber(run.baseline_dau);
    report.textContent = formatNumber(run.report_dau);
    change.textContent = formatChange(run.drop_percent);
    change.dataset.tone = run.drop_percent > 0 ? "alert" : "neutral";
    renderLayers(items);
    renderEvidencePanel(items);
    renderFollowup(run);
    renderModelExplanation(run.llm);
    renderMissingSources(run, items);
}
