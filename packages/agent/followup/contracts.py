"""Follow-up requests, supported topics and evidence-backed responses."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Topic(StrEnum):
    OVERVIEW = "overview"
    BASELINE = "baseline"
    DAILY_HISTORY = "daily_history"
    LAYERS = "layers"
    RECONCILIATION = "reconciliation"
    SOURCES = "sources"
    MEMBERSHIP = "membership"
    CLEANING = "cleaning"
    ARRIVAL = "arrival"
    RULE = "rule"
    LINEAGE = "lineage"
    METRIC_SCOPE = "metric_scope"
    CUTOFF = "cutoff"
    EVIDENCE_GAP = "evidence_gap"


TOPIC_LABELS = {
    Topic.OVERVIEW: "异常、触发条件与结论",
    Topic.BASELINE: "日报人数、七天基线与降幅",
    Topic.DAILY_HISTORY: "前七天每日的已发布人数",
    Topic.LAYERS: "四层人数与环节差异",
    Topic.RECONCILIATION: "日报与清洗人数对账",
    Topic.SOURCES: "缺失分端来源与人数",
    Topic.MEMBERSHIP: "名单差异与复算比对",
    Topic.CLEANING: "清洗漏计、多计和人数",
    Topic.ARRIVAL: "采集晚到人数及留痕",
    Topic.RULE: "当次清洗规则与原因复算",
    Topic.LINEAGE: "实际使用的采集、清洗、发布批次",
    Topic.METRIC_SCOPE: "日报统计口径与有效事件",
    Topic.CUTOFF: "当前日报的截点和时区",
    Topic.EVIDENCE_GAP: "证据缺口与原因的确认程度",
}

Stage = Literal["cleaning", "arrival", "publication"]
Source = Literal["web", "mobile"]
QuestionText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
AnswerStatus = Literal["answered", "insufficient_evidence", "clarify", "out_of_scope"]


class FollowupContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: Annotated[int, Field(strict=True, gt=0)]
    topic: Topic
    stage: Stage | None = None
    source: Source | None = None


class FollowupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: QuestionText
    context: FollowupContext | None = None


class FollowupResponse(BaseModel):
    run_id: int
    status: AnswerStatus
    answer: str
    evidence_ids: list[str] = Field(default_factory=list)
    context: FollowupContext | None = None


class QuestionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: UUID
    question: QuestionText


class FollowupTurn(BaseModel):
    id: int
    run_id: int
    request_id: UUID
    question: str
    status: Literal["queued", "running", "completed", "failed"]
    result_status: AnswerStatus | None
    answer: str | None
    evidence_ids: list[str]
    error_code: str | None
    created_at: datetime
    can_retry: bool = False
