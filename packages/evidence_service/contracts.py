"""Evidence fields shared by the internal service, Agent and report history."""

from datetime import date
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

HISTORY_DAYS = 7
FIELDS = {
    "report_window": "day dau cutoff metric_scope",
    "report_lineage": (
        "dau cutoff metric_scope recorded_publish_id publish_run_id clean_run_id ingest_run_id "
        "rule_snapshot clean_output_rows ingest_output_rows"
    ),
    "report_reconciliation": "clean_batch_rows clean_dau report_dau report_minus_clean status reason trigger_reasons",
    "layer_counts": "raw_all raw_at_cutoff clean report",
    "source_counts": "source layer dau",
    "late_arrival_users": "missing_users unverified_users missing_by_source",
    "cleaning_user_diff": (
        "ingest_rows expected_dau clean_dau clean_rows missing_users extra_users missing_sources missing_by_source"
    ),
    "replay_cleaning_rule": "replay_dau matches_clean_users",
}
NESTED_FIELDS = {
    "metric_scope": "version event_kinds sources cutoff_inclusive",
    "rule_snapshot": "version event_kinds excluded_sources cutoff cutoff_inclusive",
}


COUNT_FIELDS = set((
    "dau raw_all raw_at_cutoff clean report clean_batch_rows clean_dau report_dau report_minus_clean "
    "ingest_rows expected_dau clean_rows missing_users extra_users unverified_users replay_dau "
    "recorded_publish_id publish_run_id clean_run_id ingest_run_id clean_output_rows ingest_output_rows"
).split())
OPTIONAL_COUNTS = {
    "report_reconciliation": {"clean_dau", "report_minus_clean", "clean_batch_rows"},
    "report_lineage": {
        "recorded_publish_id", "publish_run_id", "clean_run_id", "ingest_run_id",
        "clean_output_rows", "ingest_output_rows",
    },
}


def _check_counts(identifier: str, row: dict[str, Any]) -> None:
    optional = OPTIONAL_COUNTS.get(identifier, set())
    for field in COUNT_FIELDS.intersection(row):
        value = row[field]
        if value is None and field in optional:
            continue
        if type(value) is not int or (field != "report_minus_clean" and value < 0):
            raise ValueError("Invalid numerical evidence")


class Evidence(TypedDict):
    id: str
    rows: list[dict[str, Any]]


def select_fields(row: dict[str, Any], fields: str) -> dict[str, Any]:
    return {field: row[field] for field in fields.split() if field in row}


def _metadata(value: Any, fields: str) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    selected = {}
    for key, field_value in select_fields(value, fields).items():
        if key in {"sources", "event_kinds", "excluded_sources"}:
            if isinstance(field_value, list) and all(isinstance(item, str) for item in field_value):
                selected[key] = field_value
        elif key == "cutoff_inclusive":
            selected[key] = field_value if isinstance(field_value, bool) else None
        elif isinstance(field_value, str):
            selected[key] = field_value
    return selected


def safe_evidence(items: list[dict[str, Any]]) -> list[Evidence]:
    """Select public evidence fields, including fields in nested objects."""
    safe = []
    for item in items:
        identifier = item["id"]
        if identifier not in FIELDS:
            continue
        rows = []
        for original in item["rows"]:
            row = select_fields(original, FIELDS[identifier])
            for key, fields in NESTED_FIELDS.items():
                if key in row:
                    row[key] = _metadata(row[key], fields)
            if "missing_by_source" in row:
                row["missing_by_source"] = [
                    {"source": group["source"], "missing_users": group["missing_users"]}
                    for group in (row["missing_by_source"] or [])
                    if isinstance(group, dict) and isinstance(group.get("source"), str)
                    and type(group.get("missing_users")) is int
                ]
            rows.append(row)
        safe.append({"id": identifier, "rows": rows})
    return safe


class PrecheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date


class DetailsRequest(PrecheckRequest):
    publish_run_id: Annotated[int, Field(gt=0)] | None
    version: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


def _check_source_breakdown(row: dict[str, Any]) -> None:
    groups = row["missing_by_source"]
    if not isinstance(groups, list):
        raise ValueError("Invalid source breakdown")
    for group in groups:
        if (
            not isinstance(group, dict) or set(group) != {"source", "missing_users"}
            or not isinstance(group["source"], str) or type(group["missing_users"]) is not int
            or group["missing_users"] < 0
        ):
            raise ValueError("Invalid source breakdown")


def _check_reconciliation(row: dict[str, Any]) -> None:
    status = row["status"]
    if status == "unavailable":
        if row["clean_dau"] is not None or row["report_minus_clean"] is not None:
            raise ValueError("Unavailable reconciliation contains a conclusion")
        return
    if status not in ("matched", "mismatch") or row["clean_dau"] is None:
        raise ValueError("Invalid reconciliation status")
    expected = row["report_dau"] - row["clean_dau"]
    if row["report_minus_clean"] != expected or (status == "matched") != (expected == 0):
        raise ValueError("Reconciliation status conflicts with the verified headcounts")


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    rows: list[dict[str, Any]]

    @model_validator(mode="after")
    def check_rows(self):
        if self.id not in FIELDS:
            raise ValueError("Unknown evidence type")
        if self.id not in {"report_window", "source_counts"} and len(self.rows) != 1:
            raise ValueError("Evidence must contain a single summary row")
        required = set(FIELDS[self.id].split()) - {"trigger_reasons"}
        for row in self.rows:
            if set(row) != required:
                raise ValueError("Evidence summary has missing or unexpected fields")
            _check_counts(self.id, row)
            if self.id == "replay_cleaning_rule" and type(row["matches_clean_users"]) is not bool:
                raise ValueError("Invalid replay match result")
            if self.id == "report_window" and (
                not isinstance(row["day"], str) or date.fromisoformat(row["day"]).isoformat() != row["day"]
            ):
                raise ValueError("Invalid report day")
            if self.id == "report_reconciliation":
                _check_reconciliation(row)
            if "missing_by_source" in row:
                _check_source_breakdown(row)
            if "missing_sources" in row and (
                not isinstance(row["missing_sources"], list)
                or not all(isinstance(source, str) for source in row["missing_sources"])
            ):
                raise ValueError("Invalid missing sources")
        return self


class DetailsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: list[EvidenceItem]
    replay_status: Literal["completed", "not_needed", "unavailable"]
    replay_reason: str | None = None

    @model_validator(mode="after")
    def check_details(self):
        ids = [item.id for item in self.evidence]
        required = {"layer_counts", "source_counts"}
        optional = {"late_arrival_users", "cleaning_user_diff", "replay_cleaning_rule"}
        if len(set(ids)) != len(ids) or not required <= set(ids) <= required | optional:
            raise ValueError("Invalid evidence bundle for a detailed check")
        if ("replay_cleaning_rule" in ids) != (self.replay_status == "completed"):
            raise ValueError("Replay evidence does not match its status")
        return self


class PrecheckResponse(DetailsRequest):
    evidence: list[EvidenceItem]

    @model_validator(mode="after")
    def check_precheck(self):
        ids = [item.id for item in self.evidence]
        if not ids or ids[0] != "report_window":
            raise ValueError("Report window is missing")
        rows = self.evidence[0].rows
        days = [row["day"] for row in rows]
        if days != sorted(set(days)) or any(day > self.day.isoformat() for day in days):
            raise ValueError("Report window does not match the requested day")
        if days and days[-1] == self.day.isoformat():
            if ids != ["report_window", "report_lineage", "report_reconciliation"]:
                raise ValueError("Same-day reconciliation evidence is missing")
            if self.publish_run_id != self.evidence[1].rows[0]["publish_run_id"]:
                raise ValueError("Report publication does not match its lineage")
        elif ids != ["report_window"] or self.publish_run_id is not None:
            raise ValueError("Missing report cannot have a publication reference")
        return self

