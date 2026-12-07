"""Retrieve aggregated evidence with a bounded retry for temporary failures."""

import asyncio
import logging
import os
from contextlib import closing, contextmanager
from typing import Iterator, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from packages.evidence_service.contracts import DetailsRequest, DetailsResponse, PrecheckRequest, PrecheckResponse

Response = TypeVar("Response", bound=BaseModel)

MAX_ATTEMPTS = 2
ATTEMPT_TIMEOUT_SECONDS = 8
TOTAL_TIMEOUT_SECONDS = 15
RETRY_DELAY_SECONDS = 0.3

MESSAGES = {
    "evidence_unconfigured": "内部取证服务地址或令牌未正确配置。",
    "evidence_auth_failed": "内部取证服务拒绝认证，请检查两端的取证令牌。",
    "evidence_service_unconfigured": "内部取证服务缺少令牌或业务库连接配置。",
    "evidence_database_configuration_error": "内部取证服务的业务库账号、权限或表结构配置有误。",
    "evidence_invalid_response": "内部取证服务返回的数据格式不符合约定。",
    "evidence_timeout": "内部取证请求超时，请稍后重试。",
    "evidence_network_error": "暂时无法连接内部取证服务，请稍后重试。",
    "evidence_database_unavailable": "内部取证服务暂时无法查询业务库，请稍后重试。",
    "evidence_service_unavailable": "内部取证服务暂时不可用，请稍后重试。",
    "evidence_request_rejected": "内部取证请求被拒绝，请检查接口地址、版本和服务配置。",
    "evidence_changed": "日报或初查数据已更新，暂时无法完成同批次取证。",
}
TRANSIENT_CODES = {
    "evidence_timeout", "evidence_network_error",
    "evidence_database_unavailable", "evidence_service_unavailable",
}
logger = logging.getLogger(__name__)


class EvidenceUnavailable(RuntimeError):
    """The internal evidence service could not provide a usable response."""

    def __init__(self, code: str, *, stage: str, attempts: int = 0, http_status: int | None = None):
        super().__init__(MESSAGES[code])
        self.code = code
        self.stage = stage
        self.attempts = attempts
        self.http_status = http_status


class EvidenceChanged(EvidenceUnavailable):
    """The initial evidence changed before the detailed check."""


class EvidenceSource(Protocol):
    def precheck(self, request: PrecheckRequest) -> PrecheckResponse: ...

    def details(self, request: DetailsRequest) -> DetailsResponse: ...


def _failure_code(response: httpx.Response) -> str:
    status = response.status_code
    if status in (401, 403):
        return "evidence_auth_failed"
    if status in (408, 504):
        return "evidence_timeout"
    if status == 503:
        try:
            body = response.json()
        except ValueError:
            body = None
        detail = body.get("detail") if isinstance(body, dict) else None
        if detail in ("evidence_service_unconfigured", "evidence_database_unconfigured"):
            return "evidence_service_unconfigured"
        if detail == "evidence_database_configuration_error":
            return detail
        if detail == "evidence_database_unavailable":
            return detail
    if status in (502, 503):
        return "evidence_service_unavailable"
    return "evidence_request_rejected"


class EvidenceClient:
    def __init__(self, http: httpx.AsyncClient, loop: asyncio.AbstractEventLoop):
        self.http = http
        self.loop = loop

    @classmethod
    @contextmanager
    def using(cls, http: httpx.AsyncClient) -> Iterator["EvidenceClient"]:
        with closing(asyncio.new_event_loop()) as loop:
            try:
                yield cls(http, loop)
            finally:
                loop.run_until_complete(http.aclose())

    @classmethod
    def connection(cls):
        url = os.getenv("DQ_EVIDENCE_URL", "").strip()
        token = os.getenv("DQ_EVIDENCE_TOKEN", "").strip()
        try:
            target = httpx.URL(url)
            usable = target.scheme in ("http", "https") and target.host and token and token.isascii()
        except httpx.InvalidURL:
            usable = False
        if not usable:
            raise EvidenceUnavailable("evidence_unconfigured", stage="configuration")
        return cls.using(httpx.AsyncClient(
            base_url=target, headers={"Authorization": f"Bearer {token}"},
            timeout=ATTEMPT_TIMEOUT_SECONDS, trust_env=False,
        ))

    async def _attempt(
        self, stage: str, payload: dict, response_type: type[Response], attempts: int,
    ) -> Response:
        try:
            async with asyncio.timeout(ATTEMPT_TIMEOUT_SECONDS):
                response = await self.http.post(f"/internal/evidence/{stage}", json=payload)
        except (TimeoutError, httpx.TimeoutException):
            raise EvidenceUnavailable("evidence_timeout", stage=stage, attempts=attempts) from None
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            raise EvidenceUnavailable("evidence_network_error", stage=stage, attempts=attempts) from None
        except httpx.HTTPError:
            raise EvidenceUnavailable("evidence_request_rejected", stage=stage, attempts=attempts) from None

        if response.status_code == 409:
            raise EvidenceChanged("evidence_changed", stage=stage, attempts=attempts, http_status=409)
        if not response.is_success:
            raise EvidenceUnavailable(
                _failure_code(response), stage=stage, attempts=attempts, http_status=response.status_code,
            )

        try:
            result = response_type.model_validate_json(response.content)
            if not isinstance(result, PrecheckResponse) or result.day.isoformat() == payload["day"]:
                return result
        except ValidationError:
            pass
        raise EvidenceUnavailable(
            "evidence_invalid_response", stage=stage, attempts=attempts, http_status=response.status_code,
        ) from None

    async def _request(self, stage: str, request: BaseModel, response_type: type[Response]) -> Response:
        payload = request.model_dump(mode="json")
        attempts = 0
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
                while True:
                    attempts += 1
                    try:
                        return await self._attempt(stage, payload, response_type, attempts)
                    except EvidenceUnavailable as exc:
                        if exc.code not in TRANSIENT_CODES or attempts >= MAX_ATTEMPTS:
                            raise
                        logger.warning("Retrying evidence stage=%s attempt=%s reason=%s", stage, attempts, exc.code)
                        await asyncio.sleep(RETRY_DELAY_SECONDS)
        except TimeoutError:
            raise EvidenceUnavailable("evidence_timeout", stage=stage, attempts=attempts) from None

    def precheck(self, request: PrecheckRequest) -> PrecheckResponse:
        return self.loop.run_until_complete(self._request("precheck", request, PrecheckResponse))

    def details(self, request: DetailsRequest) -> DetailsResponse:
        return self.loop.run_until_complete(self._request("details", request, DetailsResponse))

