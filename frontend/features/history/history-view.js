import { element, showNotice } from "../../shared/dom.js";
import { describeDiagnosis, formatUtc } from "../../shared/diagnosis-format.js";

const notice = document.getElementById("history-notice");
const results = document.getElementById("history-results");
const rows = document.getElementById("history-rows");

export function showHistoryNotice(message, tone) {
    showNotice(notice, message, tone);
    results.hidden = true;
}

export function selectHistoryRun(runId) {
    for (const link of rows.querySelectorAll("a[data-run-id]")) {
        const selected = runId !== null && link.dataset.runId === String(runId);
        link.closest("tr").dataset.selected = String(selected);
        if (selected) link.setAttribute("aria-current", "true");
        else link.removeAttribute("aria-current");
    }
}

export function renderHistory(runs, selectedRunId) {
    rows.replaceChildren(...runs.map(run => {
        const descriptor = describeDiagnosis(run);
        const row = element("tr");
        const date = element("td");
        const link = element("a", "history-link", run.day);
        link.href = "/workspace?run_id=" + encodeURIComponent(run.run_id) + "#diagnosis";
        link.dataset.runId = String(run.run_id);
        link.setAttribute("aria-label", "查看 " + run.day + " 的诊断 #" + run.run_id);
        const timestamp = element("time", "history-time", formatUtc(run.started_at));
        timestamp.dateTime = run.started_at;
        date.append(link, timestamp);
        const finding = element("td");
        const badge = element("span", "badge", descriptor.label);
        badge.dataset.tone = descriptor.tone;
        finding.append(badge);
        row.append(date, finding);
        return row;
    }));
    if (runs.length === 0) {
        showHistoryNotice("没有符合条件的诊断记录。", "empty");
        return;
    }
    results.hidden = false;
    showNotice(notice);
    selectHistoryRun(selectedRunId);
}
