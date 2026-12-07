"""DeepSeek adapter for explaining the evidence returned by the diagnostic workflow."""

import asyncio
import json
import logging
import os
from contextlib import closing
from time import perf_counter
from typing import Any

import httpx
from pydantic import ValidationError

from packages.ai.model_input import ModelReport
from packages.ai.report_facts import report_facts, select_facts

CHAT_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-v4-pro"
MODELS = ("deepseek-flash", DEFAULT_MODEL)
MAX_ATTEMPTS = 2
ATTEMPT_TIMEOUT_SECONDS = 8
TOTAL_TIMEOUT_SECONDS = 15
RETRY_DELAY_SECONDS = 0.3
HTTP_FAILURES = {
    401: ("invalid_api_key", "DeepSeek API 密钥无效，请检查配置。"),
    402: ("insufficient_balance", "DeepSeek API 账户余额不足。"),
}
logger = logging.getLogger(__name__)


class DeepSeekError(RuntimeError):
    """The explanation could not be completed with the configured provider."""

    def __init__(
        self, message: str, *, code: str = "model_error", attempts: int = 0, http_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.attempts = attempts
        self.http_status = http_status

    def details(self) -> dict[str, Any]:
        return {
            "error": str(self), "error_code": self.code,
            "attempts": self.attempts, "http_status": self.http_status,
        }


async def _post_report(body: bytes, key: str, run_id: int | None) -> tuple[httpx.Response, int]:
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    attempts = 0
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS), httpx.AsyncClient(timeout=ATTEMPT_TIMEOUT_SECONDS) as client:
            while True:
                attempts += 1
                try:
                    async with asyncio.timeout(ATTEMPT_TIMEOUT_SECONDS):
                        response = await client.post(CHAT_URL, content=body, headers=headers)
                except (TimeoutError, httpx.TimeoutException):
                    failure = DeepSeekError("连接 DeepSeek 或读取响应超时。", code="timeout", attempts=attempts)
                except (httpx.NetworkError, httpx.RemoteProtocolError):
                    failure = DeepSeekError("连接 DeepSeek 时发生网络错误。", code="network_error", attempts=attempts)
                else:
                    if response.is_success:
                        return response, attempts
                    status = response.status_code
                    code, message = HTTP_FAILURES.get(status, ("http_error", f"DeepSeek 接口返回 HTTP {status}。"))
                    raise DeepSeekError(message, code=code, attempts=attempts, http_status=status)

                if attempts >= MAX_ATTEMPTS:
                    raise failure from None
                logger.warning("DeepSeek retry run_id=%s attempt=%s reason=%s", run_id, attempts, failure.code)
                await asyncio.sleep(RETRY_DELAY_SECONDS)
    except TimeoutError:
        raise DeepSeekError("DeepSeek 调用超过总等待时间。", code="timeout", attempts=attempts) from None
    except httpx.RequestError:
        raise DeepSeekError("无法从 DeepSeek 获取可读取的响应。", code="request_error", attempts=attempts) from None


def model_configuration() -> tuple[str, str]:
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise DeepSeekError("当前进程未读取到 DEEPSEEK_API_KEY。", code="missing_api_key")
    model = os.getenv("DEEPSEEK_MODEL", "").strip() or DEFAULT_MODEL
    if model not in MODELS:
        raise DeepSeekError("DEEPSEEK_MODEL 必须是 deepseek-flash 或 deepseek-v4-pro。", code="invalid_model")
    return key, model


def request_json(payload: dict[str, Any], key: str, *, run_id: int | None = None):
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise DeepSeekError("模型请求无法编码为 UTF-8 JSON。", code="invalid_input") from None
    # Closing the loop does not wait for an OS DNS lookup after the deadline.
    with closing(asyncio.new_event_loop()) as loop:
        response, attempts = loop.run_until_complete(_post_report(body, key, run_id))
    try:
        result = response.json()
    except (ValueError, TypeError):
        raise DeepSeekError("DeepSeek 返回了无法解析的响应。", code="invalid_response", attempts=attempts) from None

    try:
        choice = result["choices"][0]
        if choice["finish_reason"] != "stop":
            raise DeepSeekError("DeepSeek 未完整返回诊断说明。", code="invalid_response", attempts=attempts)
        answer = json.loads(choice["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise DeepSeekError("DeepSeek 未返回约定的诊断 JSON。", code="invalid_response", attempts=attempts) from None
    return result, answer, attempts


def explain(report: dict[str, Any], *, run_id: int | None = None) -> dict[str, Any]:
    key, model = model_configuration()
    try:
        validated = ModelReport.model_validate(report)
        facts = report_facts(validated)
        prompt_data = validated.prompt_data()
        prompt_data["fact_catalog"] = [
            {"id": fact_id, "text": fact.text, "required": fact.required} for fact_id, fact in facts.items()
        ]
        content = json.dumps(prompt_data, ensure_ascii=False, allow_nan=False)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        field = ".".join(str(part) for part in issue["loc"]) or "report"
        raise DeepSeekError(f"模型输入校验失败（{field}，{issue['type']}）。", code="invalid_input") from None
    except (TypeError, ValueError):
        raise DeepSeekError("模型输入无法转换为有效 JSON。", code="invalid_input") from None
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    '你是数据质量诊断助手。请从 fact_catalog 选择最有助于本次排查的 1 至 4 条事实并排序。'
                    '只输出 JSON 对象，格式为 {"fact_ids":["published_dau"]}。'
                    '示例中的编号仅在对应事实实际存在时可选。只返回已有事实编号，不要写说明、数字或证据编号。'
                ),
            },
            {"role": "user", "content": content},
        ],
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": 512,
    }
    started = perf_counter()
    result, answer, attempts = request_json(payload, key, run_id=run_id)
    elapsed_ms = round((perf_counter() - started) * 1000)

    try:
        selected = select_facts(answer, facts)
    except ValueError:
        raise DeepSeekError("模型解释未通过事实校验。", code="fact_validation_failed", attempts=attempts) from None
    return {
        "provider": "deepseek",
        "requested_model": model,
        "model": result.get("model") or model,
        "summary": "".join(fact["text"] for fact in selected),
        "facts": selected,
        "evidence_ids": list(dict.fromkeys(evidence_id for fact in selected for evidence_id in fact["evidence_ids"])),
        "elapsed_ms": elapsed_ms,
        "attempts": attempts,
        "usage": result.get("usage"),
    }
