import { getDiagnosis, getHistory, startDiagnosis } from "./api/diagnosis-api.js";
import { renderDiagnosis, showDiagnosisNotice } from "./features/diagnosis/diagnosis-view.js";
import { renderHistory, selectHistoryRun, showHistoryNotice } from "./features/history/history-view.js";

const diagnosisForm = document.getElementById("diagnosis-form");
const dateInput = document.getElementById("diagnosis-date");
const submitButton = document.getElementById("diagnosis-submit");
const historyForm = document.getElementById("history-form");
const historyDate = document.getElementById("history-date");
const historyRows = document.getElementById("history-rows");
const diagnosisPanel = document.getElementById("diagnosis");

let selectedRunId = null;
let activeHistoryDay = "";
let detailRequest = 0;
let historyRequest = 0;

function routeRun() {
    return new URL(window.location.href).searchParams.get("run_id");
}

function prefillDate() {
    const day = new URLSearchParams(window.location.search).get("day");
    dateInput.value = day || "";
    if (dateInput.value) return true;
    dateInput.value = new Date().toISOString().slice(0, 10);
    return false;
}

function showReport(run, navigation) {
    selectedRunId = run.run_id;
    dateInput.value = run.day;
    renderDiagnosis(run);
    selectHistoryRun(selectedRunId);

    const url = new URL(window.location.href);
    if (navigation !== "none" && url.searchParams.get("run_id") !== String(run.run_id)) {
        url.searchParams.delete("day");
        url.searchParams.set("run_id", run.run_id);
        if (navigation === "replace") window.history.replaceState(null, "", url);
        else window.history.pushState(null, "", url);
    }
}

async function refreshHistory() {
    const request = ++historyRequest;
    showHistoryNotice("正在加载历史记录…");
    try {
        const records = await getHistory(activeHistoryDay);
        if (request !== historyRequest) return [];
        renderHistory(records, selectedRunId);
        return records;
    } catch (error) {
        if (request === historyRequest) showHistoryNotice(error.message, "error");
        return [];
    }
}

async function openRun(runId, navigation = "push") {
    const request = ++detailRequest;
    showDiagnosisNotice("正在读取诊断记录…");
    try {
        const run = await getDiagnosis(runId);
        if (request === detailRequest) showReport(run, navigation);
    } catch (error) {
        if (request === detailRequest) showDiagnosisNotice(error.message, "error");
    }
}

diagnosisForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (submitButton.disabled || !dateInput.value) return;
    const request = ++detailRequest;
    const day = dateInput.value;
    submitButton.disabled = true;
    submitButton.textContent = "诊断中…";
    showDiagnosisNotice("正在核对数据并生成诊断报告…");
    try {
        const run = await startDiagnosis(day);
        if (request === detailRequest) showReport(run, "push");
    } catch (error) {
        if (request === detailRequest) showDiagnosisNotice(error.message, "error");
    } finally {
        submitButton.disabled = false;
        submitButton.textContent = "开始诊断";
        void refreshHistory();
    }
});

historyForm.addEventListener("submit", event => {
    event.preventDefault();
    activeHistoryDay = historyDate.value;
    void refreshHistory();
});

document.getElementById("history-reset").addEventListener("click", () => {
    historyDate.value = "";
    activeHistoryDay = "";
    void refreshHistory();
});

historyRows.addEventListener("click", event => {
    const link = event.target.closest("a[data-run-id]");
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    void openRun(link.dataset.runId);
    diagnosisPanel.scrollIntoView({ block: "start" });
});

window.addEventListener("popstate", () => {
    const runId = routeRun();
    if (runId) {
        void openRun(runId, "none");
        return;
    }

    detailRequest++;
    selectedRunId = null;
    prefillDate();
    selectHistoryRun(null);
    showDiagnosisNotice();
});

const prefilled = prefillDate();
const initialRun = routeRun();
if (initialRun) void openRun(initialRun, "none");
void refreshHistory().then(records => {
    if (!initialRun && !prefilled && detailRequest === 0 && records.length) void openRun(records[0].run_id, "replace");
});
