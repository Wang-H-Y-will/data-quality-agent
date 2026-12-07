"""Request and response contracts for the diagnosis API."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class DiagnosisRequest(BaseModel):
    day: date


class EvidenceResponse(BaseModel):
    id: str
    position: int
    rows: list[dict[str, Any]]


class DiagnosisListItem(BaseModel):
    run_id: int
    day: date
    status: Literal["running", "completed", "failed"]
    started_at: datetime
    finding: str | None
    report_dau: int | None


class ModelFactResponse(BaseModel):
    id: str
    text: str
    evidence_ids: list[str]


class ModelExplanationResponse(BaseModel):
    status: Literal["completed", "unavailable"]
    provider: str
    model: str | None = None
    requested_model: str | None = None
    summary: str | None = None
    facts: list[ModelFactResponse] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    elapsed_ms: int | None = None
    usage: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None
    http_status: int | None = None
    attempts: int | None = None

    @model_validator(mode="before")
    @classmethod
    def mask_unverified_history(cls, explanation: Any) -> Any:
        if isinstance(explanation, dict) and explanation.get("status") == "completed" and not explanation.get("facts"):
            return {
                "status": "unavailable", "provider": explanation.get("provider", "deepseek"),
                "error_code": "legacy_unverified", "error": "这条历史模型解释未经过事实校验。",
            }
        return explanation


class DiagnosisResponse(DiagnosisListItem):
    finished_at: datetime | None
    baseline_dau: float | None
    drop_percent: float | None
    summary: str | None
    error_detail: str | None
    evidence: list[EvidenceResponse]
    llm: ModelExplanationResponse | None = None
