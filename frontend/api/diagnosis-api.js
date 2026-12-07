async function requestJson(path, options = {}) {
    let response;
    try {
        response = await fetch(path, { cache: "no-store", ...options });
    } catch {
        throw new Error("无法连接诊断服务，请检查服务是否已启动。");
    }

    const data = await response.json().catch(() => null);
    if (!response.ok) {
        const detail = data?.detail;
        const message = typeof detail === "string" ? detail : detail?.message;
        const runId = Number.isInteger(detail?.run_id) ? `（诊断编号 ${detail.run_id}）` : "";
        throw new Error((message || "请求失败，请检查输入后重试。") + runId);
    }
    if (data === null) {
        throw new Error("诊断服务返回了无法读取的结果。");
    }
    return data;
}

export function startDiagnosis(day) {
    return requestJson("/diagnoses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day }),
    });
}

export function getDiagnosis(runId) {
    return requestJson("/diagnoses/" + encodeURIComponent(runId));
}

export function getHistory(day) {
    const query = new URLSearchParams({ limit: "20" });
    if (day) query.set("day", day);
    return requestJson("/diagnoses?" + query.toString());
}

function questionPath(runId) {
    return "/diagnoses/" + encodeURIComponent(runId) + "/questions";
}

export function getQuestions(runId, signal) {
    return requestJson(questionPath(runId), { signal });
}

export function askDiagnosis(runId, question, requestId, signal) {
    return requestJson(questionPath(runId), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, request_id: requestId }),
        signal,
    });
}

export function retryQuestion(runId, turnId, signal) {
    return requestJson(questionPath(runId) + "/" + encodeURIComponent(turnId) + "/retry", {
        method: "POST",
        signal,
    });
}
