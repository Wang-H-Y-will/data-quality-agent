"""Validate diagnostic facts and select the evidence sent to the model."""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, FiniteFloat, StringConstraints
from pydantic import ValidationInfo, field_validator


def _parse_day(value: object) -> object:
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            raise ValueError("日期必须是有效的 YYYY-MM-DD") from None
        if day.isoformat() != value:
            raise ValueError("日期必须是有效的 YYYY-MM-DD")
        return day
    return value


ReportDay = Annotated[date, BeforeValidator(_parse_day)]
UserCount = Annotated[int, Field(ge=0)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

EVIDENCE_FIELDS = {
    "report_window": ("day", "dau", "metric_scope"),
    "report_lineage": ("publish_run_id", "clean_run_id", "ingest_run_id", "cutoff", "metric_scope", "rule_snapshot"),
    "report_reconciliation": ("clean_dau", "report_dau", "report_minus_clean", "status", "reason", "trigger_reasons"),
    "layer_counts": ("raw_all", "raw_at_cutoff", "clean", "report"),
    "source_counts": ("source", "layer", "dau"),
    "late_arrival_users": ("missing_users", "unverified_users", "missing_by_source"),
    "cleaning_user_diff": ("expected_dau", "clean_dau", "missing_users", "extra_users", "missing_by_source"),
    "replay_cleaning_rule": ("replay_dau", "matches_clean_users"),
}


class StrictInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class MetricScope(StrictInput):
    version: str | None = None
    event_kinds: list[str] | None = None
    sources: list[str] | None = None
    cutoff_inclusive: bool | None = None


class CleaningRule(StrictInput):
    version: str | None = None
    event_kinds: list[str] | None = None
    excluded_sources: list[str] | None = None
    cutoff: str | None = None
    cutoff_inclusive: bool | None = None


class MissingBySource(StrictInput):
    source: NonEmptyText
    missing_users: UserCount


class EvidenceRow(StrictInput):
    day: ReportDay | None = None
    dau: UserCount | None = None
    publish_run_id: int | None = None
    clean_run_id: int | None = None
    ingest_run_id: int | None = None
    cutoff: str | None = None
    metric_scope: MetricScope | None = None
    rule_snapshot: CleaningRule | None = None
    report_minus_clean: int | None = None
    status: Literal["matched", "mismatch", "unavailable"] | None = None
    reason: str | None = None
    trigger_reasons: list[str] | None = None
    raw_all: UserCount | None = None
    raw_at_cutoff: UserCount | None = None
    clean: UserCount | None = None
    report: UserCount | None = None
    source: NonEmptyText | None = None
    layer: NonEmptyText | None = None
    expected_dau: UserCount | None = None
    clean_dau: UserCount | None = None
    report_dau: UserCount | None = None
    missing_users: UserCount | None = None
    unverified_users: UserCount | None = None
    extra_users: UserCount | None = None
    missing_by_source: list[MissingBySource] | None = None
    replay_dau: UserCount | None = None
    matches_clean_users: bool | None = None


class ModelEvidence(StrictInput):
    id: NonEmptyText
    rows: list[EvidenceRow]

    @field_validator("rows", mode="before")
    @classmethod
    def select_columns(cls, rows: Any, info: ValidationInfo) -> Any:
        if not isinstance(rows, list):
            return rows
        columns = EVIDENCE_FIELDS.get(info.data.get("id"), ())
        return [
            {key: row[key] for key in columns if key in row} if isinstance(row, dict) else row
            for row in rows
        ]


class ModelReport(StrictInput):
    day: ReportDay
    finding: NonEmptyText
    summary: NonEmptyText
    baseline_dau: Annotated[FiniteFloat, Field(ge=0)] | None = None
    report_dau: UserCount | None = Field(default=None, validate_default=True)
    drop_percent: FiniteFloat | None = None
    evidence: list[ModelEvidence] = Field(min_length=1)

    @field_validator("report_dau")
    @classmethod
    def check_report_count(cls, count: int | None, info: ValidationInfo) -> int | None:
        finding = info.data.get("finding")
        if finding and finding != "missing_report" and count is None:
            raise ValueError("当天日报人数缺失")
        return count

    @field_validator("evidence")
    @classmethod
    def check_evidence(cls, evidence: list[ModelEvidence]) -> list[ModelEvidence]:
        selected = [item for item in evidence if item.id in EVIDENCE_FIELDS]
        if not selected:
            raise ValueError("缺少可发送的诊断证据")
        if len({item.id for item in selected}) != len(selected):
            raise ValueError("诊断证据编号重复")
        return selected

    def prompt_data(self) -> dict[str, Any]:
        facts = self.model_dump(mode="json", exclude={"evidence"})
        facts["evidence"] = [item.model_dump(mode="json", exclude_unset=True) for item in self.evidence]
        return facts
