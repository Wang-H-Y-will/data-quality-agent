"""Collect read-only evidence from the publication and its upstream batches."""

import hashlib
import json
from datetime import date, timedelta

from psycopg import Connection
from typing import Literal

from packages.agent.cleaning_diagnosis import includes_cutoff, metric_definition, report_scope_changed, rule_issue
from packages.evidence_service.contracts import (
    HISTORY_DAYS, DetailsRequest, DetailsResponse, Evidence, PrecheckResponse, safe_evidence,
)
from packages.evidence_service.reconciliation import reconcile_report
from packages.tools.arrival_evidence import late_arrival_users
from packages.tools.cleaning_evidence import cleaning_user_diff, replay_cleaning_rule, report_lineage
from packages.tools.queries import layer_counts, report_window, source_counts


class EvidenceChanged(RuntimeError):
    """The evidence no longer matches the preceding check."""


def collect_precheck(db: Connection, day: date) -> PrecheckResponse:
    window = report_window(db, (day - timedelta(days=HISTORY_DAYS)).isoformat(), day.isoformat())
    items = [window]
    publish_run_id = None
    if window["rows"] and window["rows"][-1]["day"] == day.isoformat():
        lineage = report_lineage(db, day.isoformat())
        batch = lineage["rows"][0]
        publish_run_id = batch["publish_run_id"]
        items.extend([lineage, reconcile_report(db, day.isoformat(), batch)])
    evidence = safe_evidence(items)
    serialized = json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return PrecheckResponse(
        day=day, publish_run_id=publish_run_id, evidence=evidence,
        version=hashlib.sha256(serialized.encode()).hexdigest(),
    )


def _verify_cleaning(
    db: Connection, day: str, batch: dict, *, scope_changed: bool,
) -> tuple[list[Evidence], Literal["completed", "not_needed", "unavailable"], str | None]:
    ingest_id, clean_id = batch["ingest_run_id"], batch["clean_run_id"]
    scope = batch["metric_scope"]
    if ingest_id is None or clean_id is None:
        return [], "unavailable", "batch_lineage_missing"
    if metric_definition(scope) is None:
        return [], "unavailable", "metric_scope_missing"

    cutoff = batch["cutoff"]
    inclusive = includes_cutoff(scope)
    diff = cleaning_user_diff(
        db, day, cutoff, ingest_id, clean_id, scope["event_kinds"], scope["sources"],
        cutoff_inclusive=inclusive,
    )
    checks = [diff]
    counts = diff["rows"][0]
    recorded_counts_match = all(
        batch[f"{stage}_output_rows"] in (None, counts[f"{stage}_rows"]) for stage in ("ingest", "clean")
    )
    rule = batch["rule_snapshot"]
    if not recorded_counts_match:
        return checks, "unavailable", "batch_rows_mismatch"
    if not (counts["missing_users"] or counts["extra_users"] or scope_changed):
        return checks, "not_needed", None
    if rule is None:
        return checks, "unavailable", "rule_snapshot_missing"
    if rule_issue(rule, cutoff, inclusive):
        return checks, "unavailable", "rule_snapshot_unusable"
    checks.append(replay_cleaning_rule(
        db, day, cutoff, ingest_id, clean_id, rule["event_kinds"], rule["excluded_sources"],
        cutoff_inclusive=inclusive,
    ))
    return checks, "completed", None


def collect_details(db: Connection, request: DetailsRequest) -> DetailsResponse:
    initial = collect_precheck(db, request.day)
    if (
        initial.version != request.version
        or initial.publish_run_id != request.publish_run_id
        or len(initial.evidence) < 3
    ):
        raise EvidenceChanged()

    window, lineage, _ = initial.evidence
    batch = lineage.rows[0]
    day = request.day.isoformat()
    cutoff = batch["cutoff"]
    batch_ids = (batch["ingest_run_id"], batch["clean_run_id"])
    scope = batch["metric_scope"]
    inclusive = includes_cutoff(scope)
    items = [
        layer_counts(db, day, cutoff, *batch_ids, cutoff_inclusive=inclusive),
        source_counts(db, day, cutoff, *batch_ids, cutoff_inclusive=inclusive),
    ]
    if batch["ingest_run_id"] is not None and metric_definition(scope) is not None:
        items.append(late_arrival_users(
            db, day, cutoff, scope["event_kinds"], scope["sources"], cutoff_inclusive=inclusive,
        ))
    cleaning, status, reason = _verify_cleaning(db, day, batch, scope_changed=report_scope_changed(window.rows))
    items.extend(cleaning)
    return DetailsResponse(evidence=safe_evidence(items), replay_status=status, replay_reason=reason)



class LocalEvidence:
    """Use an administrator's existing transaction for fixture verification only."""

    def __init__(self, db: Connection):
        self.db = db

    def precheck(self, request) -> PrecheckResponse:
        return collect_precheck(self.db, request.day)

    def details(self, request: DetailsRequest) -> DetailsResponse:
        return collect_details(self.db, request)
