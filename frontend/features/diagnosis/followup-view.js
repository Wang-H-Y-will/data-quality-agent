import { askDiagnosis, getQuestions, retryQuestion } from "../../api/diagnosis-api.js";
import { element, showNotice } from "../../shared/dom.js";
import { evidenceButton } from "./evidence-view.js";

const panel = document.getElementById("diagnosis-followup");
const form = document.getElementById("followup-form");
const input = document.getElementById("followup-question");
const send = document.getElementById("followup-send");
const list = document.getElementById("followup-turns");
const notice = document.getElementById("followup-notice");
const suggestions = document.getElementById("followup-suggestions");
const pollMs = 1000;
const pendingLabels = {
    queued: "问题已保存，等待处理。",
    running: "正在核对这份报告…",
    failed: "这次追问未能完成。",
};
let active = null;

function isPending(turn) {
    return turn.status === "queued" || turn.status === "running";
}

function updateControls(view) {
    const busy = view.sending || !view.loaded || view.turns.some(isPending);
    send.disabled = busy;
    for (const button of suggestions.querySelectorAll("button")) button.disabled = busy;
    for (const button of list.querySelectorAll("[data-retry]")) button.disabled = busy;
    form.setAttribute("aria-busy", String(busy));
}

function renderTurn(turn, view) {
    const item = element("li", "followup-turn");
    item.dataset.status = turn.result_status || turn.status;
    const question = element("p", "followup-user-question", turn.question);
    const answer = element("p", "followup-answer", turn.answer || pendingLabels[turn.status]);
    const actions = element("div", "followup-evidence");
    for (const id of turn.evidence_ids) {
        const button = evidenceButton(id);
        if (button) {
            const arrow = element("span", "followup-arrow");
            arrow.setAttribute("aria-hidden", "true");
            button.classList.add("followup-pill", "followup-pill-evidence");
            button.append(arrow);
            actions.append(button);
        }
    }
    if (turn.can_retry) {
        const retry = element("button", "followup-pill followup-pill-evidence", "重试");
        retry.type = "button";
        retry.dataset.retry = "";
        retry.addEventListener("click", () => void submit(view, () =>
            retryQuestion(view.runId, turn.id, view.controller.signal)));
        actions.append(retry);
    }
    item.append(question, answer, actions);
    return item;
}

function renderTurns(view, turns) {
    const snapshot = JSON.stringify(turns);
    if (snapshot !== view.snapshot) {
        view.turns = turns;
        view.snapshot = snapshot;
        list.replaceChildren(...turns.map(turn => renderTurn(turn, view)));
    }
    updateControls(view);
}

function pendingSubmission(view) {
    try {
        return JSON.parse(sessionStorage.getItem(view.storageKey)) || view.unconfirmed;
    } catch {
        return view.unconfirmed;
    }
}

function rememberSubmission(view, submission) {
    view.unconfirmed = submission;
    try {
        if (submission) sessionStorage.setItem(view.storageKey, JSON.stringify(submission));
        else sessionStorage.removeItem(view.storageKey);
    } catch {
        // This tab still retains the request ID when storage is unavailable.
    }
}

function reconcileSubmission(view, turns) {
    const pending = pendingSubmission(view);
    if (pending && turns.some(turn => turn.request_id === pending.id)) {
        rememberSubmission(view, null);
        if (input.value.trim() === view.sentQuestion) input.value = "";
    }
}

async function refresh(view) {
    if (view !== active || view.reading || view.sending) return;
    clearTimeout(view.timer);
    view.reading = true;
    const revision = view.revision;
    let failed = false;
    try {
        const turns = await getQuestions(view.runId, view.controller.signal);
        if (view !== active || revision !== view.revision) return;
        view.loaded = true;
        reconcileSubmission(view, turns);
        renderTurns(view, turns);
        if (!pendingSubmission(view)) showNotice(notice);
    } catch (error) {
        if (view !== active || revision !== view.revision) return;
        failed = true;
        showNotice(notice, "暂时无法读取追问记录，正在重试。", "error");
    } finally {
        view.reading = false;
        if (view === active && (failed || revision !== view.revision || view.turns.some(isPending))) {
            view.timer = setTimeout(() => void refresh(view), pollMs);
        }
    }
}

async function submit(view, sendRequest) {
    if (!view || view !== active || view.sending || !view.loaded || view.turns.some(isPending)) return;
    view.sending = true;
    view.revision += 1;
    updateControls(view);
    showNotice(notice, "正在提交…");
    try {
        const result = await sendRequest();
        if (!result || view !== active) return;
        if (pendingSubmission(view)?.id === result.request_id) rememberSubmission(view, null);
        renderTurns(view, [
            ...view.turns.filter(turn => turn.id !== result.id).map(turn => ({ ...turn, can_retry: false })),
            result,
        ].sort((left, right) => left.id - right.id));
        showNotice(notice);
    } catch (error) {
        if (view === active) showNotice(notice, error.message, "error");
    } finally {
        view.sending = false;
        if (view === active) {
            updateControls(view);
            void refresh(view);
        }
    }
}

function submitQuestion() {
    const view = active;
    const question = input.value.trim();
    if (!view || !question) return;
    void submit(view, async () => {
        const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(question));
        if (view !== active) return null;
        const fingerprint = Array.from(new Uint8Array(digest)).join(".");
        const pending = pendingSubmission(view);
        const id = pending?.fingerprint === fingerprint ? pending.id : crypto.randomUUID();
        view.sentQuestion = question;
        rememberSubmission(view, { id, fingerprint });
        const turn = await askDiagnosis(view.runId, question, id, view.controller.signal);
        if (view === active && input.value.trim() === question) input.value = "";
        return turn;
    });
}

form.addEventListener("submit", event => {
    event.preventDefault();
    submitQuestion();
});

suggestions.addEventListener("click", event => {
    const option = event.target.closest("button[data-question]");
    if (!option || option.disabled) return;
    input.value = option.dataset.question;
    submitQuestion();
});

window.addEventListener("focus", () => {
    if (active) void refresh(active);
});

export function renderFollowup(run = null) {
    const runId = run?.status === "completed" ? run.run_id : null;
    panel.hidden = runId === null;
    if (runId === (active?.runId ?? null)) return;
    if (active) {
        clearTimeout(active.timer);
        active.controller.abort();
    }
    active = null;
    list.replaceChildren();
    input.value = "";
    showNotice(notice);
    if (runId !== null) {
        active = {
            runId, controller: new AbortController(), turns: [], loaded: false, revision: 0,
            storageKey: "dq-followup-unconfirmed:" + runId,
        };
        updateControls(active);
        void refresh(active);
    }
}
